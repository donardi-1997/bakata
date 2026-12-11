"""Native initial C1 backend. Caller holds release lock and verified fence.

Reuse existing pinned DB/gateway validators and initial runtime profile.
Never restore data, change release pointer, or mutate the gateway. Explicit
cold recovery may start the exact pinned database with the gateway ready.
The caller must hold the lock and keep the access fence closed.
"""
import ipaddress
import json
import os
from pathlib import Path
import stat
import tempfile

import bakata_c1_initial_activation as a
import bakata_c1_swap_journal as j
import bakata_prod_upstream as up
import bakata_prod_boot as boot
from bakata_prod_release_executor import verify_release
from bakata_c1_native_backend import NativeBackend, PREVIOUS, NEXT
from bakata_c1_initial_profile import InitialRuntime


class InitialBackend(NativeBackend):
    def runtime(self,row):
        return InitialRuntime(row,releases=up.RELEASES,current=self.current)

    def pins(self,row,*,allow_stopped_db=False):
        a.validate(row)
        base,app,out=(self.one("network",n) for n in (up.NETWORK,up.C1_APP,up.C1_OUT))
        j.require(base["Id"]==row["base_network_id"] and base["Name"]==up.NETWORK
                  and base["Internal"] is True and base["Driver"]=="bridge"
                  and base.get("EnableIPv6") is False
                  and len(base["IPAM"]["Config"])==1
                  and base["IPAM"]["Config"][0]["Subnet"]==str(up.SUBNET),
                  "c1-initial-base-network-drift")
        gateway=self.one("container",row["gateway_id"])
        policy=dict(schema="bakata-c1-wordpress-topology-v1",wordpress_id=row["candidate_id"] or row["original_id"],
                    **{k:row[k] for k in ("gateway_id","gateway_image","app_network_id","outbound_network_id")})
        allowed={row["candidate_id"]} if row["candidate_id"] else set()
        up.validate_commerce_gateway((policy,app,gateway,out),allowed)
        db=self.database(row,base)
        j.require((allow_stopped_db or db["State"]["Running"] is True) and gateway["State"]["Running"] is True
                  and gateway["State"].get("Health",{}).get("Status")=="healthy",
                  "c1-initial-infrastructure-not-ready")
        return base,app,out,gateway,db

    def profile(self,info,row,role):
        expected=row["original_id"] if role=="original" else row["candidate_id"]
        j.require(role in ("original","candidate") and j.is_id(expected) and info["Id"]==expected,
                  "c1-initial-identity-drift")
        self.runtime(row)._validate(info,up.RELEASES/row["release"])
        j.require(info["Image"]==self.one("image",up.WP_IMAGE)["Id"],
                  "c1-initial-image-drift")

    def inventory(self,row,*,allow_stopped_db=False):
        base,app,out,gateway,db=self.pins(row,allow_stopped_db=allow_stopped_db)
        allowed={row["original_id"],row["candidate_id"]}
        slots={}
        live=set()
        for slot,name in (("canonical",up.WP),("previous",PREVIOUS),("next",NEXT)):
            info=self.inspect(name)
            slots[slot]=info["Id"] if info else None
            if info is None:
                continue
            j.require(info["Id"] in allowed and info["Name"]=="/"+name,"unknown-container")
            role="original" if info["Id"]==row["original_id"] else "candidate"
            self.profile(info,row,role)
            if info["State"]["Running"]:
                live.add(info["Id"])
                networks=[(base,row["base_ip"])]
                if role=="candidate":
                    networks.append((app,"172.30.246.3"))
                for net,address in networks:
                    endpoint=(net.get("Containers") or {}).get(info["Id"],{})
                    j.require(endpoint.get("Name")==name and bool(endpoint.get("IPv4Address"))
                              and str(ipaddress.ip_interface(endpoint["IPv4Address"]).ip)==address,
                              "c1-initial-live-endpoint-drift")
        db_live={db["Id"]} if db["State"]["Running"] else set()
        j.require((db["State"]["Running"] or not live) and len(live)<=1
                  and set(base.get("Containers") or {})==live|db_live
                  and set(app.get("Containers") or {})==({row["candidate_id"]}&live)|{gateway["Id"]},
                  "c1-initial-network-membership-drift")
        release=up.resolve_release(self.current,up.RELEASES)
        return dict(slots=slots,policy=up.read_commerce_policy(),pointer_release=release.name,
                    database_id=db["Id"],gateway_id=gateway["Id"],gateway_image=gateway["Image"],
                    base_network_id=base["Id"],app_network_id=app["Id"],outbound_network_id=out["Id"])

    def prepare_cold_recovery(self,row,*,archived):
        """Explicit recovery with pinned gateway already healthy; no live boot authority.

        Inspect the full inventory before any startup. A pending rollback starts
        only DB; the ordinary rollback path selects the original afterwards.
        A committed or archived transaction starts only its exact canonical WP.
        Retain the fence and evidence on failures; retries revalidate custody.
        """
        data=self.inventory(row,allow_stopped_db=True)
        plan=a.recovery_plan(row,**data)
        j.require(plan["state"] in ("rollback-required","verify-committed"),
                  plan.get("reason","c1-initial-cold-plan-drift"))
        committed=row["phase"]=="committed"
        selected=row["candidate_id"] if committed else row["original_id"] if archived else None
        if archived:
            j.require(data["slots"]==dict(canonical=selected,previous=None,next=None)
                      and data["policy"]==(a.expected_policy(row) if committed else None),
                      "c1-initial-cold-archive-drift")
        if selected is not None:
            j.require(data["slots"]["canonical"]==selected,"c1-initial-cold-selected-drift")
            info=self.one("container",selected)
            self.profile(info,row,"candidate" if committed else "original")
            j.require(set(info["NetworkSettings"]["Networks"] or {})==
                      ({up.NETWORK,up.C1_APP} if committed else {up.NETWORK}),
                      "c1-initial-cold-endpoints-missing")
        verify_release(up.RELEASES/row["release"])
        db=self.database(row,self.one("network",up.NETWORK))
        if not db["State"]["Running"]:
            # The stopped inventory has already rejected foreign slots and
            # any live WordPress; never start a DB for an unknown candidate.
            self.run("start",row["database_id"])
        def ready():
            verified=self.database(row,self.one("network",up.NETWORK))
            j.require(verified["State"]["Running"] is True,"c1-initial-cold-db-stopped")
            self.run("exec",row["database_id"],"healthcheck.sh","--connect",
                     "--innodb_initialized",timeout=8)
            return True
        boot.retry(ready)
        self.inventory(row)
        if selected is not None:
            if committed:
                self.start_candidate(selected,row)
                self.verify_candidate(selected,row)
            else:
                self.start_original(selected,row)
                self.verify_original(selected,row)

    def checked(self,identity,row,role):
        data=self.inventory(row)
        plan=a.recovery_plan(row,**data)
        j.require(plan["state"]!="reconciliation-required",plan.get("reason"))
        j.require(identity in data["slots"].values(),"c1-initial-container-untracked")
        info=self.one("container",identity)
        self.profile(info,row,role)
        return info

    def verify(self,identity,row,role):
        info=self.checked(identity,row,role)
        release=up.RELEASES/row["release"]
        verify_release(release)
        self.runtime(row).verify_runtime(identity)
        context=up.commerce_context()
        rows=[json.loads(self.run("inspect","--type=container","--format",boot.FORMAT,n))
              for n in (up.WP,up.DB)]
        net=self.one("network",up.NETWORK)
        j.require(boot.validate_pinned(net,*rows,release,commerce=context)==(True,True)
                  and up.resolve(net,*rows,release,commerce=context)==row["base_ip"]+":80",
                  "c1-initial-runtime-unverified")
        return info

    def capture_original(self,row):
        self.captured=self.verify(row["original_id"],row,"original")

    def park_original(self,identity,row):
        info=self.checked(identity,row,"original")
        if info["State"]["Running"]:
            self.run("stop","--time","20",identity)
        # Stop first; detach only the exact previously pinned base network.
        info=self.checked(identity,row,"original")
        if up.NETWORK in (info["NetworkSettings"]["Networks"] or {}):
            self.run("network","disconnect",row["base_network_id"],identity)
        info=self.checked(identity,row,"original")
        if info["Name"]!="/"+PREVIOUS:
            self.run("rename",identity,PREVIOUS)

    def create_candidate(self,row):
        j.require(self.captured is not None,"c1-initial-template-missing")
        try:
            identity=self.runtime(row).create_candidate(self.captured)
        finally:
            self.captured=None
        candidate=a.advance(row,"candidate-recorded",identity)
        info=self.checked(identity,candidate,"candidate")
        j.require(not info["State"]["Running"] and info["Name"]=="/"+NEXT
                  and set(info["NetworkSettings"]["Networks"] or {})=={up.NETWORK},
                  "c1-initial-candidate-not-stopped")
        return identity

    def attach_promote(self,identity,row):
        info=self.checked(identity,row,"candidate")
        j.require(not info["State"]["Running"],"c1-initial-candidate-running")
        if up.C1_APP not in (info["NetworkSettings"]["Networks"] or {}):
            self.run("network","connect","--ip","172.30.246.3",row["app_network_id"],identity)
        info=self.checked(identity,row,"candidate")
        if info["Name"]!="/"+up.WP:
            self.run("rename",identity,up.WP)

    def replace_policy(self,previous,new,row):
        expected=a.expected_policy(row)
        j.require((previous,new) in ((None,expected),(expected,None))
                  and up.read_commerce_policy()==previous,"c1-initial-policy-cas-failed")
        info=self.checked(row["candidate_id"],row,"candidate")
        j.require(not info["State"]["Running"],"c1-initial-policy-candidate-running")
        for parent in up.C1_POLICY.parents:
            st=parent.lstat()
            j.require(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022,
                      "c1-initial-policy-parent-unsafe")
        if new is None:
            up.C1_POLICY.unlink()
        else:
            fd,name=tempfile.mkstemp(prefix=".c1-initial-",dir=up.C1_POLICY.parent)
            temporary=Path(name)
            try:
                with os.fdopen(fd,"w") as stream:
                    os.fchmod(stream.fileno(),0o600)
                    json.dump(new,stream,sort_keys=True)
                    stream.flush()
                    os.fsync(stream.fileno())
                j.require(up.read_commerce_policy() is None,"c1-initial-policy-cas-failed")
                os.replace(temporary,up.C1_POLICY)
            finally:
                temporary.unlink(missing_ok=True)
        fd=os.open(up.C1_POLICY.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        j.require(up.read_commerce_policy()==new,"c1-initial-policy-write-unverified")

    def start_candidate(self,identity,row):
        info=self.checked(identity,row,"candidate")
        j.require(info["Name"]=="/"+up.WP and up.read_commerce_policy()==a.expected_policy(row)
                  and set(info["NetworkSettings"]["Networks"] or {})=={up.NETWORK,up.C1_APP},
                  "c1-initial-candidate-start-drift")
        if not info["State"]["Running"]:
            self.run("start",identity)

    def verify_candidate(self,identity,row):
        self.verify(identity,row,"candidate")

    def stop_candidate(self,identity,row):
        info=self.checked(identity,row,"candidate")
        if info["State"]["Running"]:
            self.run("stop","--time","20",identity)

    def remove_candidate(self,identity,row):
        info=self.checked(identity,row,"candidate")
        j.require(not info["State"]["Running"] and up.read_commerce_policy() is None,
                  "c1-initial-remove-candidate-refused")
        self.run("rm",identity)

    def restore_original(self,identity,row):
        info=self.checked(identity,row,"original")
        j.require(up.read_commerce_policy() is None,"c1-initial-legacy-policy-present")
        if info["Name"]!="/"+up.WP:
            self.run("rename",identity,up.WP)
        info=self.checked(identity,row,"original")
        if up.NETWORK not in (info["NetworkSettings"]["Networks"] or {}):
            args=["network","connect"]
            if row["legacy_static"]:
                args+=["--ip",row["base_ip"]]
            for alias in row["legacy_aliases"]:
                args+=["--alias",alias]
            self.run(*args,row["base_network_id"],identity)

    def start_original(self,identity,row):
        info=self.checked(identity,row,"original")
        j.require(info["Name"]=="/"+up.WP and up.read_commerce_policy() is None
                  and set(info["NetworkSettings"]["Networks"] or {})=={up.NETWORK},
                  "c1-initial-legacy-start-drift")
        if not info["State"]["Running"]:
            self.run("start",identity)

    def verify_original(self,identity,row):
        self.verify(identity,row,"original")

    def retire_original(self,identity,row):
        info=self.checked(identity,row,"original")
        j.require(row["phase"]=="committed" and info["Name"]=="/"+PREVIOUS
                  and not info["State"]["Running"],"c1-initial-retire-refused")
        self.run("rm",identity)

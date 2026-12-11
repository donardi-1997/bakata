"""Separate legacy and initial C1 profiles over the same immutable release.

No activation authority. The candidate is created stopped, using the exact
reviewed original template. Commercial HTTP is not enabled here; effective
application configuration is a separate reviewed precondition.
"""
import copy
import os
from pathlib import Path

import bakata_c1_initial_activation as a
import bakata_c1_swap_journal as j
import bakata_prod_runtime_adapter as base
import bakata_prod_upstream as up
from bakata_c1_runtime_profile import CommerceRuntime


class InitialRuntime(base.RuntimeAdapter):
    # Reuse the existing anonymous descriptor custody, not a named env file.
    _environment_file = CommerceRuntime._environment_file

    def __init__(self,row,*,releases=up.RELEASES,current=up.CURRENT,docker=base.DOCKER):
        a.validate(row)
        super().__init__(releases=releases,current=current,docker=docker)
        self.record=copy.deepcopy(row)
        self.next=up.WP+"-c1-next"
        self.previous=up.WP+"-c1-previous"

    def run(self,*args,input=None,timeout=120):
        fd=getattr(self,"_env_fd",None)
        if fd is not None:
            # The image must have been verified locally by the native backend.
            base._require(args[0]=="create","c1-initial-create-required")
            args=(args[0],"--pull=never",*args[1:])
            # CommerceRuntime.run checks descriptor binding and passes the fd.
            # Its no-fd super() path is not used on this separate class.
            base._require("--env-file" in args and
                          args[args.index("--env-file")+1]==str(Path("/proc/self/fd")/str(fd)),
                          "c1-initial-env-operation-refused")
            import subprocess
            process=subprocess.run([self.docker,*args],input=input,capture_output=True,
                                   timeout=timeout,pass_fds=(fd,))
            base._require(process.returncode==0,"docker-operation-failed")
            return process.stdout
        return super().run(*args,input=input,timeout=timeout)

    def _validate(self,info,release):
        r=self.record
        base._require(Path(release)==self.releases/r["release"],"c1-initial-release-drift")
        identity=info.get("Id")
        candidate=r["candidate_id"] is not None and identity==r["candidate_id"]
        base._require(identity==r["original_id"] or candidate,"c1-initial-foreign-runtime")
        config,host=info.get("Config") or {},info.get("HostConfig") or {}
        base._require((host.get("RestartPolicy") or {}).get("Name")=="no"
                      and not host.get("DeviceRequests") and not host.get("PidMode")
                      and not (host.get("IpcMode") or "").startswith("host")
                      and not host.get("PublishAllPorts"),"c1-initial-host-access-drift")
        running=(info.get("State") or {}).get("Running")
        base._require(type(running) is bool,"c1-initial-running-unverified")
        name=info.get("Name")
        base._require(name in ("/"+up.WP,"/"+(self.next if candidate else self.previous))
                      and (not running or name=="/"+up.WP),"c1-initial-slot-drift")
        nets=(info.get("NetworkSettings") or {}).get("Networks") or {}
        allowed={up.NETWORK,up.C1_APP} if candidate else {up.NETWORK}
        base._require(set(nets)<=allowed and (not running or set(nets)==allowed),
                      "c1-initial-network-drift")
        mounts=info.get("Mounts") or []
        clients=[m for m in mounts if m.get("Destination")==up.C1_CLIENT_TARGET]
        if candidate:
            base._require(len(clients)==1 and clients[0].get("Type")=="bind"
                          and clients[0].get("Source")==up.C1_CLIENT_SOURCE
                          and clients[0].get("RW") is False
                          and (config.get("Labels") or {}).get("bakata.c1.transaction")==r["transaction"],
                          "c1-initial-candidate-custody")
        else:
            base._require(not clients and "bakata.c1.transaction" not in (config.get("Labels") or {}),
                          "c1-initial-legacy-custody")
        for network,nid,address in ((up.NETWORK,r["base_network_id"],r["base_ip"]),
                                    (up.C1_APP,r["app_network_id"],"172.30.246.3")):
            if network not in nets:
                continue
            binding=nets[network]
            base._require(binding.get("NetworkID")==nid or
                          (not running and binding.get("NetworkID")==""),
                          "c1-initial-network-id-drift")
            base._require(not binding.get("GlobalIPv6Address"),"c1-initial-ipv6-drift")
            static=(binding.get("IPAMConfig") or {}).get("IPv4Address")
            if candidate:
                base._require(static==address and (not running or binding.get("IPAddress")==address),
                              "c1-initial-static-address-drift")
            else:
                base._require(static==address if r["legacy_static"] else static in (None,""),
                              "c1-initial-legacy-allocation-drift")
                base._require(not running or binding.get("IPAddress")==address,
                              "c1-initial-legacy-address-drift")
            if network==up.NETWORK:
                # Docker adds the current container name and short ID itself.
                ignored={up.WP,self.next,self.previous,identity[:12],identity}
                aliases=sorted(set(binding.get("Aliases") or [])-ignored)
                base._require(aliases==r["legacy_aliases"],"c1-initial-alias-drift")
        standard=dict(info,Mounts=[m for m in mounts if m not in clients],
                      NetworkSettings=dict(info.get("NetworkSettings") or {},
                                           Networks={k:v for k,v in nets.items() if k==up.NETWORK}))
        return super()._validate(standard,release)

    def _creation_labels(self,config):
        return dict(super()._creation_labels(config),**{"bakata.c1.transaction":self.record["transaction"]})

    def _extra_create_args(self,template,release):
        return ["--mount",f"type=bind,source={up.C1_CLIENT_SOURCE},target={up.C1_CLIENT_TARGET},readonly"]

    def create_candidate(self,captured_original):
        r=self.record
        release=self.releases/r["release"]
        base._require(r["phase"]=="prepared" and captured_original.get("Id")==r["original_id"]
                      and captured_original.get("State",{}).get("Running") is True,
                      "c1-initial-template-unverified")
        config,_=self._validate(captured_original,release)
        env=config.get("Env") or []
        base._require(all(isinstance(v,str) and "=" in v and not any(c in v for c in "\n\r\0")
                          for v in env),"c1-initial-environment-format")
        keys=[v.split("=",1)[0] for v in env]
        base._require(len(set(keys))==len(keys),"c1-initial-environment-duplicate")
        raw=super().create(self.next,captured_original,release,address=r["base_ip"])
        try:
            identity=raw.decode("ascii").strip()
        except (AttributeError,UnicodeError):
            raise base.RuntimeAdapterError("c1-initial-candidate-id-invalid") from None
        a.advance(r,"candidate-recorded",identity)
        return identity

    def verify_runtime(self,identity):
        r=self.record
        base._require(j.is_id(identity),"c1-initial-runtime-id-invalid")
        actual=super().verify(identity,self.releases/r["release"])
        base._require(actual==identity,"c1-initial-runtime-id-drift")
        if identity==r["candidate_id"]:
            probe=self.run("exec","--user","33:33",identity,"/bin/sh","-c",
                         "test -r /run/bakata-commerce-client/config.json && "
                         "test -r /run/bakata-commerce-client/proxy-ca.pem && "
                         "test ! -w /run/bakata-commerce-client/config.json",timeout=10)
            base._require(probe==b"","c1-initial-client-probe-unexpected-output")
        return actual

    def apply(self,release):
        raise base.RuntimeAdapterError("c1-initial-no-release-apply")

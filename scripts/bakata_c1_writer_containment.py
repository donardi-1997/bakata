"""Reviewed external-writer inventory for the prelaunch C1 host.

This is a bounded deny-by-default inventory, not a sandbox for root or
arbitrary PHP. Call only under the shared operations lock and after the
appropriate native backend validates the exact transaction inventory.
No policy issuance, activation, Docker exec, WordPress bootstrap or writes.
"""
import json
import os
from pathlib import Path, PurePosixPath
import re

import bakata_c1_host_containment as host
import bakata_c1_initial_activation as initial
import bakata_c1_swap_journal as j
import bakata_prod_upstream as up

POLICY = Path("/etc/bakata-commerce/external-writers.json")
SCHEMA = "bakata-c1-external-writers-v1"
DOCKER = "/usr/bin/docker"
SYSTEMCTL = "/usr/bin/systemctl"
UNIT = re.compile(r"[A-Za-z0-9_.:@\\-]{1,200}\.(?:timer|service)")
VOLUME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
FORMAT = ('{"id":{{json .Id}},"name":{{json .Name}},'
          '"image":{{json .Image}},"running":{{json .State.Running}},'
          '"restart":{{json .HostConfig.RestartPolicy.Name}},'
          '"network_mode":{{json .HostConfig.NetworkMode}},'
          '"networks":{{json .NetworkSettings.Networks}},'
          '"mounts":{{json .Mounts}},"privileged":{{json .HostConfig.Privileged}},'
          '"pid":{{json .HostConfig.PidMode}},"ipc":{{json .HostConfig.IpcMode}},'
          '"cap_add":{{json .HostConfig.CapAdd}},"devices":{{json .HostConfig.Devices}},'
          '"device_requests":{{json .HostConfig.DeviceRequests}}}')


def parse(raw):
    return json.loads(raw, object_pairs_hook=j.unique)


def transaction_scope(row, backend):
    """Only exclude IDs established by the phase-appropriate native backend."""
    is_initial = row.get("schema") == initial.SCHEMA
    row = initial.validate(row) if is_initial else j.validate(row)
    inventory = backend.inventory(row, allow_stopped_db=True) if is_initial else backend.inventory(row)
    old = row["original_id"] if is_initial else row["old_policy"]["wordpress_id"]
    gateway = row["gateway_id"] if is_initial else row["old_policy"]["gateway_id"]
    releases = [row["release"]] if is_initial else sorted([row["old_release"], row["new_release"]])
    slots = inventory["slots"]
    allowed = {old} | ({row["candidate_id"]} if row["candidate_id"] else set())
    j.require(type(slots) is dict and set(slots)==set(j.SLOTS)
              and all(v is None or v in allowed for v in slots.values())
              and inventory["database_id"]==row["database_id"]
              and inventory["gateway_id"]==gateway, "c1-writers-scope-drift")
    present = [v for v in slots.values() if v is not None]
    ids = present + [row["database_id"], gateway]
    j.require(len(set(ids))==len(ids), "c1-writers-duplicate-identity")
    return set(ids), releases


def external_profile(row):
    """Prelaunch permits only stopped, non-restarting, isolated foreign objects."""
    j.require(type(row) is dict and set(row)=={
        "id","name","image","running","restart","network_mode","networks",
        "mounts","privileged","pid","ipc","cap_add","devices","device_requests"
    } and j.is_id(row["id"]) and isinstance(row["name"],str)
        and row["name"].startswith("/") and re.fullmatch(r"sha256:[0-9a-f]{64}",row["image"])
        and row["running"] is False and row["restart"]=="no"
        and row["network_mode"]=="none" and set(row["networks"] or {})=={"none"}
        and row["privileged"] is False and not row["pid"]
        and row["ipc"] in ("","private","shareable","none")
        and not row["cap_add"] and not row["devices"] and not row["device_requests"]
        and type(row["mounts"]) is list, "c1-writers-external-profile-denied")
    volumes = []
    protected = {"bakata-recovery-wp-data-v3-20261208","bakata-recovery-db-data-v3-20261208"}
    for m in row["mounts"]:
        name=m.get("Name")
        j.require(m.get("Type")=="volume" and isinstance(name,str) and VOLUME.fullmatch(name)
                  and name not in protected and m.get("Driver")=="local"
                  and m.get("Source")=="/var/lib/docker/volumes/"+name+"/_data"
                  and isinstance(m.get("Destination"),str)
                  and PurePosixPath(m["Destination"]).is_absolute()
                  and ".." not in PurePosixPath(m["Destination"]).parts
                  and type(m.get("RW")) is bool, "c1-writers-external-mount-denied")
        volumes.append({"name":name,"destination":m["Destination"],"rw":m["RW"]})
    j.require(len({v["destination"] for v in volumes})==len(volumes),
              "c1-writers-external-mount-duplicate")
    return {"id":row["id"],"name":row["name"],"image":row["image"],
            "volumes":sorted(volumes,key=lambda v:v["destination"])}


def collect_external(excluded):
    ids=host.command(DOCKER,"ps","-aq","--no-trunc").decode("ascii").splitlines()
    j.require(len(ids)<=64 and len(set(ids))==len(ids) and all(j.is_id(v) for v in ids)
              and excluded<=set(ids),"c1-writers-docker-inventory-drift")
    result={}
    for ident in sorted(set(ids)-excluded):
        row=parse(host.command(DOCKER,"inspect","--type=container","--format",FORMAT,ident))
        j.require(row.get("id")==ident,"c1-writers-inspect-identity-drift")
        profile=external_profile(row)
        for volume in profile["volumes"]:
            data=parse(host.command(DOCKER,"volume","inspect","--format",
                '{"name":{{json .Name}},"driver":{{json .Driver}},"options":{{json .Options}},"mountpoint":{{json .Mountpoint}}}',
                volume["name"]))
            j.require(data=={"name":volume["name"],"driver":"local","options":None,
                             "mountpoint":"/var/lib/docker/volumes/"+volume["name"]+"/_data"}
                      or data=={"name":volume["name"],"driver":"local","options":{},
                                "mountpoint":"/var/lib/docker/volumes/"+volume["name"]+"/_data"},
                      "c1-writers-external-volume-driver-denied")
        result[ident]=profile
    again=host.command(DOCKER,"ps","-aq","--no-trunc").decode("ascii").splitlines()
    j.require(len(again)==len(ids) and set(again)==set(ids),"c1-writers-docker-inventory-changed")
    return result


def timer_definitions():
    installed=host.command(SYSTEMCTL,"list-unit-files","--type=timer","--no-legend","--no-pager","--full")
    loaded=host.command(SYSTEMCTL,"list-units","--all","--type=timer","--no-legend","--no-pager","--plain","--full")
    timers={}
    for line in installed.decode().splitlines():
        fields=line.split()
        j.require(len(fields)>=2 and UNIT.fullmatch(fields[0]) and fields[0].endswith(".timer")
                  and fields[0] not in timers,"c1-writers-timer-inventory-invalid")
        timers[fields[0]]=fields[1]
    for line in loaded.decode().splitlines():
        fields=line.split()
        j.require(len(fields)>=4 and UNIT.fullmatch(fields[0]) and fields[0].endswith(".timer"),
                  "c1-writers-loaded-timer-invalid")
        timers.setdefault(fields[0],"loaded-only")
    j.require(len(timers)<=128,"c1-writers-timer-inventory-too-large")
    result={}
    for name,state in sorted(timers.items()):
        row={"state":state,"sha256":host.sha(host.command(SYSTEMCTL,"cat",name))}
        if name.endswith("@.timer"):
            # Templates are not runnable units. Pin definitions, and separately
            # inventory any loaded instance and its actual triggered service.
            j.require(state in ("disabled","static","indirect"),"c1-writers-timer-template-state")
            row["targets"]={}
        else:
            targets=host.command(SYSTEMCTL,"show","--property=Triggers","--value",name).decode().split()
            j.require(len(targets)==1 and UNIT.fullmatch(targets[0]) and targets[0].endswith(".service"),
                      "c1-writers-timer-target-unverified")
            row["targets"]={targets[0]:host.sha(host.command(SYSTEMCTL,"cat",targets[0]))}
        result[name]=row
    return result


def verify(row, backend):
    """Refuse drift against separately reviewed, exact inventory policy."""
    j.require(os.geteuid()==0 and Path("/proc/sys/kernel/hostname").read_text().strip()==up.HOST,
              "c1-writers-wrong-host")
    raw=host.read_private(POLICY,private=True)
    policy=parse(raw)
    excluded,releases=transaction_scope(row,backend)
    j.require(type(policy) is dict and set(policy)=={"schema","host","review","releases","expected"}
              and policy["schema"]==SCHEMA and policy["host"]==up.HOST
              and isinstance(policy["review"],str) and bool(policy["review"].strip())
              and policy["releases"]==releases and type(policy["expected"]) is dict,
              "c1-writers-policy-invalid")
    actual={"external_containers":collect_external(excluded),"timer_definitions":timer_definitions()}
    j.require(actual==policy["expected"] and host.read_private(POLICY,private=True)==raw,
              "c1-writers-evidence-drift")
    return {"state":"external-writer-inventory-matched","deployment_authorized":False,
            "activation_authorized":False}

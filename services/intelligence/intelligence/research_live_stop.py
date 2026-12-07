"""Independent emergency egress closure; no activation or removal path.

Install only a scoped, unconditional drop table. Keep it after cleanup
because Docker may complete an outstanding create after the controller dies.
A separate trusted lifecycle controller must persist the exact intent before
any live bridge creation. This module never consumes a grant or reads secrets.
"""
from dataclasses import asdict
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

from .research_live_egress import EgressBinding

STATE=Path("/var/lib/bakata-research/live-egress")
NFT="/usr/sbin/nft"
MAX_OUTPUT=1024*1024


def _state(state):
    if os.geteuid()!=0 or not isinstance(state,Path) or not state.is_absolute():
        raise ValueError("Trusted emergency recovery required")
    info=state.lstat()
    if (state.resolve()!=state or not stat.S_ISDIR(info.st_mode)
            or info.st_uid!=0 or info.st_gid!=0 or stat.S_IMODE(info.st_mode)!=0o700):
        raise ValueError("Private recovery state required")
    return info


def persist_intent(state,binding):
    info=_state(state)
    if type(binding) is not EgressBinding:
        raise ValueError("Exact egress intent required")
    raw=json.dumps({"schema":"bakata-live-stop-intent-v1","binding":asdict(binding)},
                   sort_keys=True,separators=(",",":")).encode("ascii")
    dirfd=os.open(state,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        s=os.fstat(dirfd)
        if (s.st_dev,s.st_ino)!=(info.st_dev,info.st_ino):
            raise ValueError("Recovery directory identity changed")
        fd=os.open("current.json",os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=dirfd)
        with os.fdopen(fd,"wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.fsync(dirfd)
    finally:
        os.close(dirfd)


def _unique(pairs):
    result={}
    for key,value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key]=value
    return result


def load_intent(state):
    _state(state)
    fd=os.open(state/"current.json",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(f.fileno())
        if (not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_gid!=0 or s.st_nlink!=1
                or stat.S_IMODE(s.st_mode)!=0o600 or not 0<s.st_size<=4096):
            raise ValueError("Invalid emergency intent metadata")
        raw=f.read(4097)
    if len(raw)>4096:
        raise ValueError("Emergency intent exceeds bound")
    record=json.loads(raw,object_pairs_hook=_unique)
    if not isinstance(record,dict) or set(record)!={"schema","binding"} or record["schema"]!="bakata-live-stop-intent-v1":
        raise ValueError("Unknown emergency intent")
    return EgressBinding(**record["binding"])


def command(args,payload=None):
    p=subprocess.run([NFT,*args],input=payload,stdout=subprocess.PIPE,
                     stderr=subprocess.DEVNULL,timeout=5,check=False,
                     env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C"})
    if p.returncode or len(p.stdout)>MAX_OUTPUT:
        raise RuntimeError("Emergency firewall operation uncertain")
    return p.stdout.decode("utf-8")


class EmergencyStop:
    def __init__(self,binding,execute=command):
        if os.geteuid()!=0 or type(binding) is not EgressBinding:
            raise ValueError("Trusted scoped recovery required")
        self.binding=binding
        self.table="bk_stop_"+binding.run[-16:]
        self.execute=execute

    def payload(self):
        table=self.table
        bridge=self.binding.bridge
        lines=[f"create table inet {table}"]
        for hook in ("forward","input","output"):
            lines.append(f"add chain inet {table} stop_{hook} {{ type filter hook {hook} priority -20; policy accept; }}")
        for chain,key in (("forward","iifname"),("forward","oifname"),("input","iifname"),("output","oifname")):
            lines.append(f'add rule inet {table} stop_{chain} {key} "{bridge}" drop')
        return ("\n".join(lines)+"\n").encode("ascii")

    def expected(self):
        rows=[{"table":{"family":"inet","name":self.table}}]
        common={"family":"inet","table":self.table}
        for hook in ("forward","input","output"):
            rows.append({"chain":{**common,"name":"stop_"+hook,"type":"filter","hook":hook,"prio":-20,"policy":"accept"}})
        for chain,key in (("forward","iifname"),("forward","oifname"),("input","iifname"),("output","oifname")):
            rows.append({"rule":{**common,"chain":"stop_"+chain,"expr":[
                {"match":{"op":"==","left":{"meta":{"key":key}},"right":self.binding.bridge}},
                {"drop":None}]}})
        return rows

    @staticmethod
    def _objects(raw):
        data=json.loads(raw,object_pairs_hook=_unique)
        if not isinstance(data,dict) or set(data)!={"nftables"} or not isinstance(data["nftables"],list):
            raise ValueError("Unknown nftables listing")
        rows=data["nftables"]
        if not rows or not isinstance(rows[0],dict) or set(rows[0])!={"metainfo"} or rows[0]["metainfo"].get("json_schema_version")!=1:
            raise ValueError("Unknown nftables JSON schema")
        result=[]
        for row in rows[1:]:
            if not isinstance(row,dict) or len(row)!=1:
                raise ValueError("Invalid nftables object")
            name,obj=next(iter(row.items()))
            if not isinstance(obj,dict):
                raise ValueError("Invalid nftables object metadata")
            result.append({name:{k:v for k,v in obj.items() if k!="handle"}})
        return result

    def verify(self):
        rows=self._objects(self.execute(["-j","list","table","inet",self.table]))
        if rows!=self.expected():
            raise ValueError("Emergency guard rules drifted")
        return True

    def close(self):
        # Independent of the main lease and normal filter. No removal or open.
        tables=self._objects(self.execute(["-j","list","tables"]))
        if any(set(row)!={"table"} for row in tables):
            raise ValueError("Unknown table inventory")
        owned=[row for row in tables if row["table"].get("family")=="inet" and row["table"].get("name")==self.table]
        if len(owned)>1:
            raise ValueError("Ambiguous guard identity")
        if not owned:
            self.execute(["-f","-"],self.payload())
        self.verify()
        return {"state":"emergency-drop-verified","run":self.binding.run,"guard_retained":True}


def recover(state):
    return EmergencyStop(load_intent(state)).close()


def main():
    if len(sys.argv)!=1:
        raise ValueError("Fixed recovery invocation required")
    # Missing intent in an existing state directory is a failed precondition,
    # not a successful recovery. The boot unit may skip only absent state.
    print(json.dumps(recover(STATE),sort_keys=True))


if __name__=="__main__":
    try:
        main()
    except Exception:
        print("Emergency egress closure unconfirmed; preserve evidence",file=sys.stderr)
        raise SystemExit(1) from None

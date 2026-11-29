"""Durable local fixture credential lifecycle, trusted disposable Linux host.

A slot is claimed before delivery and released only by the original supervisor
after tracked children stop and its private delivery directory is removed.
No restart/recovery by guessing process identity, no cloud revocation.
"""
from contextlib import closing
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time

from intelligence.research_local_receipts import LocalReceipts
from intelligence.research_mtls_package import sync_dir
from intelligence.research_fixture_secret_versions import pair_bindings,binding,digest,load_version

MAX_RUNS=100
MAX_CHILDREN=4


def private_directory(path,mode):
    p=Path(path)
    if not p.is_absolute() or p.is_symlink():
        raise ValueError("Absolute fixture directory required")
    s=p.stat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid!=0 or stat.S_IMODE(s.st_mode)!=mode:
        raise ValueError("Unexpected fixture directory identity")
    return s


class Lifecycle:
    @classmethod
    def initialize(cls,root):
        root=Path(root)
        private_directory(root,0o700)
        if any(root.iterdir()):
            raise ValueError("Fresh lifecycle workspace required")
        (root/"state").mkdir(mode=0o700)
        (root/"runs").mkdir(mode=0o711)
        with closing(LocalReceipts.initialize(root/"state"/"delivery.sqlite")) as r:
            r._txn(r._put(r._key("7","DELIVERY-SLOT"),None,{"state":"idle","count":0}))
        root.chmod(0o711)
        sync_dir(root)
        return cls(root)

    def __init__(self,root):
        if sys.platform!="linux" or os.getuid()!=0 or os.geteuid()!=0:
            raise ValueError("Dedicated Linux root fixture supervisor required")
        self.root=Path(root)
        private_directory(self.root,0o711)
        private_directory(self.root/"state",0o700)
        private_directory(self.root/"runs",0o711)
        self.r=LocalReceipts(self.root/"state"/"delivery.sqlite")
        self.key=self.r._key("7","DELIVERY-SLOT")
        self.owned=None
        self.children=[]
        try: self.status()
        except BaseException:
            self.r.close()
            raise

    def close(self):
        # Closing a handle is deliberately not a successful cleanup.
        self.r.close()

    def status(self):
        s=self.r._read(self.key)
        if (s is None or s.get("state") not in ("idle","claimed","cleanup-required")
            or type(s.get("count")) is not int or not 0<=s["count"]<=MAX_RUNS):
            raise ValueError("Invalid delivery lifecycle state")
        if s["state"]=="idle":
            if set(s)!={"state","count"}: raise ValueError("Invalid idle slot")
        elif (set(s)!={"state","count","run","until"}
              or not isinstance(s["run"],str) or not re.fullmatch(r"fixture-[a-z0-9-]{1,40}",s["run"])
              or type(s["until"]) is not int):
            raise ValueError("Invalid claimed slot")
        return s

    def claim(self,run,until):
        if not isinstance(run,str) or not re.fullmatch(r"fixture-[a-z0-9-]{1,40}",run):
            raise ValueError("Synthetic run required")
        now=int(time.time())
        if type(until) is not int or not now+30<=until<=now+1800:
            raise ValueError("Bounded authorization required")
        s=self.status()
        if self.owned is not None or s["state"]!="idle" or s["count"]>=MAX_RUNS:
            raise ValueError("Delivery lifecycle blocked")
        if any((self.root/"runs").iterdir()):
            raise ValueError("Unexpected prior delivery material")
        key=self.r._key("7","DELIVERY#"+run)
        claimed={"state":"claimed","count":s["count"]+1,"run":run,"until":until}
        self.r._txn(self.r._put(self.key,s,claimed),self.r._put(key,None,claimed))
        path=self.root/"runs"/run
        path.mkdir(mode=0o711)
        info=private_directory(path,0o711)
        sync_dir(path.parent)
        self.owned=(run,info.st_dev,info.st_ino)
        return path

    def _owned(self):
        s=self.status()
        if self.owned is None or s["state"]=="idle" or self.owned[0]!=s["run"]:
            raise ValueError("Original supervisor required; slot remains blocked")
        key=self.r._key("7","DELIVERY#"+s["run"])
        if self.r._read(key)!=s: raise ValueError("Delivery record mismatch")
        return s,key

    def pin_versions(self,proxy,worker):
        s,_=self._owned()
        now=int(time.time())
        pair=pair_bindings(proxy,worker,now=now)
        if s["state"]!="claimed" or self.children or any(
            (b["descriptor"]["run"],b["descriptor"]["until"])!=(s["run"],s["until"])
            for b in pair.values()):
            raise ValueError("Version admission outside delivery claim")
        key=self.r._key("7","DELIVERY-VERSIONS#"+s["run"])
        record={"run":s["run"],"until":s["until"],"bindings":pair,
                "digests":{role:digest(b) for role,b in pair.items()}}
        self.r._txn(self.r._check(self.key,s),self.r._put(key,None,record))

    def read_version(self,role,reader):
        s,_=self._owned()
        now=int(time.time())
        if role not in ("proxy","worker") or s["state"]!="claimed" or now>=s["until"]:
            raise ValueError("Fixture secret read blocked")
        key=self.r._key("7","DELIVERY-VERSIONS#"+s["run"])
        record=self.r._read(key)
        if record is None or (record["run"],record["until"])!=(s["run"],s["until"]):
            raise ValueError("Pinned fixture pair required")
        pair=pair_bindings(record["bindings"]["proxy"],record["bindings"]["worker"],now=now)
        if record["digests"]!={r:digest(b) for r,b in pair.items()}:
            raise ValueError("Fixture binding digest mismatch")
        b=pair[role]
        readkey=self.r._key("7","DELIVERY-READ#"+s["run"]+"#"+role)
        # Consume before invoking the reader. Failure, expiry, timeout or
        # process loss never authorizes another read of this role/run.
        self.r._txn(self.r._check(self.key,s),self.r._check(key,record),
                    self.r._put(readkey,None,{"binding_sha256":digest(b),"state":"consumed"}))
        raw=load_version(reader,b,now=now)
        binding(b,now=int(time.time()))
        if self.status()!=s:
            raise ValueError("Delivery claim changed during read")
        return raw

    def spawn(self,args,**kwargs):
        # Trusted fixture harness only: no CLI/externally supplied commands.
        s,_=self._owned()
        if s["state"]!="claimed" or time.time()>=s["until"] or len(self.children)>=MAX_CHILDREN:
            raise ValueError("Delivery process launch blocked")
        p=subprocess.Popen(args,**kwargs)
        self.children.append(p)
        return p

    def revoke(self):
        s,key=self._owned()
        if s["state"]=="claimed":
            next_state=dict(s,state="cleanup-required")
            self.r._txn(self.r._put(self.key,s,next_state),self.r._put(key,s,next_state))
            s=next_state
        # Attempt to stop every tracked child independently. No PID recovery
        # or signals to an inferred process. These fixed lab children do not
        # create long-lived descendants.
        failed=False
        for p in self.children:
            try:
                if p.poll() is None:
                    p.kill()
                p.communicate(timeout=5)
                if p.poll() is None: failed=True
            except (OSError,subprocess.TimeoutExpired):
                failed=True
        if failed:
            raise ValueError("Unconfirmed fixture process stop; cleanup required")
        path=self.root/"runs"/s["run"]
        try:
            info=private_directory(path,0o711)
            if (info.st_dev,info.st_ino)!=self.owned[1:]:
                raise ValueError("Delivery directory replaced")
            # Withdraw traversal before unlinking any package. This is local
            # access revocation, not revocation of a copied X.509 key.
            path.chmod(0o700)
            sync_dir(path)
            # On Linux shutil.rmtree is fd-based; never follow a role symlink.
            if not shutil.rmtree.avoids_symlink_attacks:
                raise ValueError("Safe directory removal unavailable")
            shutil.rmtree(path)
            sync_dir(path.parent)
        except BaseException:
            # Do not restore access or release the slot after partial cleanup.
            raise
        if path.exists() or path.is_symlink() or any(path.parent.iterdir()):
            raise ValueError("Residual delivery material; cleanup required")
        closed=dict(s,state="closed",closed_at=int(time.time()),children=len(self.children))
        self.r._txn(self.r._put(self.key,s,{"state":"idle","count":s["count"]}),self.r._put(key,s,closed))
        self.owned=None
        self.children=[]
        return {"run":s["run"],"state":"closed","provider_queries":0}

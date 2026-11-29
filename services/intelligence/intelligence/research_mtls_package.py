"""Offline role-bound mTLS package materializer, fixture-only.

The trusted issuer supplies an independently pinned descriptor. No cloud SDK,
supplier token, environment secret, or live transport. A private single-use
destination is claimed before publishing the package. Never log raw input.
"""
import argparse
from datetime import datetime,timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import time

from .dropify_catalog import unique
from .research_receipts import timestamp
from .storage import encode

SCHEMA="bakata-fixture-mtls-package-v1"
MAX_RAW=16384
FILES={"ca.pem","leaf.pem","leaf.key","peer.txt"}
DESC={"schema","run","role","until","ca_sha256","leaf_sha256","peer"}
ENVELOPE={"schema","run","role","until","files"}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def descriptor(value,*,now):
    timestamp(now)
    if not isinstance(value,dict) or set(value)!=DESC or value["schema"]!=SCHEMA:
        raise ValueError("Invalid pinned fixture descriptor")
    run,role,until=value["run"],value["role"],value["until"]
    if (not isinstance(run,str) or not re.fullmatch(r"fixture-[a-z0-9-]{1,40}",run)
        or role not in ("proxy","worker") or type(until) is not int or not now+30<=until<=now+1800
        or any(not isinstance(value[k],str) or not re.fullmatch(r"[0-9a-f]{64}",value[k]) for k in ("ca_sha256","leaf_sha256"))):
        raise ValueError("Invalid pinned fixture scope")
    peer=value["peer"]
    if not isinstance(peer,str) or (role=="proxy" and not re.fullmatch(r"[0-9a-f]{64}",peer)) or (role=="worker" and peer!="proxy."+run+".invalid"):
        raise ValueError("Invalid pinned fixture peer")
    return dict(value)


def _pem(value,kind):
    if not isinstance(value,str) or not 0<len(value)<=8192:
        raise ValueError("Invalid fixture PEM")
    pattern=r"-----BEGIN "+kind+r"-----\n[A-Za-z0-9+/=\n]+-----END "+kind+r"-----\n?"
    if not re.fullmatch(pattern,value) or "\r" in value:
        raise ValueError("Invalid fixture PEM")
    return value


def _cert(value):
    _pem(value,"CERTIFICATE")
    return ssl.PEM_cert_to_DER_cert(value)


def parse(raw,expected,*,now):
    d=descriptor(expected,now=now)
    try:
        if not isinstance(raw,bytes) or not 0<len(raw)<=MAX_RAW:
            raise ValueError()
        e=json.loads(raw,object_pairs_hook=unique)
        if not isinstance(e,dict) or set(e)!=ENVELOPE or any(e[k]!=d[k] for k in ("schema","run","role","until")):
            raise ValueError()
        f=e["files"]
        if not isinstance(f,dict) or set(f)!=FILES or f["peer.txt"]!=d["peer"]+"\n":
            raise ValueError()
        if not hmac.compare_digest(sha(_cert(f["ca.pem"])),d["ca_sha256"]) or not hmac.compare_digest(sha(_cert(f["leaf.pem"])),d["leaf_sha256"]):
            raise ValueError()
        _pem(f["leaf.key"],"PRIVATE KEY")
        return {k:f[k].encode("ascii") for k in FILES}
    except (ValueError,TypeError,UnicodeError,KeyError,ssl.SSLError):
        raise ValueError("Fixture package rejected") from None


def private_root(path):
    path=Path(path)
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("Private absolute destination required")
    info=path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:
        raise ValueError("Private destination required")
    return path


def write_new(path,data):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def sync_dir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)


def verify_crypto(root,d,*,now):
    # OpenSSL only receives private paths, no key material or arbitrary options.
    # Validates strict chain, EKU, hostname and validity at both endpoints.
    purpose="sslserver" if d["role"]=="proxy" else "sslclient"
    args=["openssl","verify","-x509_strict","-purpose",purpose]
    if d["role"]=="proxy": args+=["-verify_hostname","proxy."+d["run"]+".invalid"]
    for at in (now,d["until"]-1):
        p=subprocess.run(args+["-attime",str(at),"-CAfile",str(root/"ca.pem"),str(root/"leaf.pem")],
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            env={"PATH":"/usr/bin:/bin","LANG":"C"},timeout=5)
        if p.returncode: raise ValueError("Fixture certificate verification failed")
    # Reject certificates with validity beyond the authorization, even if the
    # chain is otherwise valid. The issuer's exact expiry is part of the scope.
    for name in ("ca.pem","leaf.pem"):
        cert=ssl._ssl._test_decode_cert(str(root/name))
        if ssl.cert_time_to_seconds(cert["notAfter"])!=d["until"]:
            raise ValueError("Fixture certificate expiry mismatch")
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if d["role"]=="proxy" else ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_cert_chain(str(root/"leaf.pem"),str(root/"leaf.key"),password=lambda:"")
    ctx.load_verify_locations(cafile=str(root/"ca.pem"))


def materialize(raw,expected,root,*,clock=time.time):
    now=int(clock())
    d=descriptor(expected,now=now)
    files=parse(raw,d,now=now)
    root=private_root(root)
    if any(root.iterdir()):
        raise ValueError("Fresh single-use destination required")
    # A durable claim prevents retry after an interrupted initializer. No
    # application may consume the package until the final bundle is published.
    write_new(root/".claimed",encode({"run":d["run"],"role":d["role"],"until":d["until"]}).encode())
    sync_dir(root)
    scratch=Path(tempfile.mkdtemp(prefix=".staging-",dir=root))
    try:
        for name,data in files.items(): write_new(scratch/name,data)
        verify_crypto(scratch,d,now=now)
        descriptor(d,now=int(clock()))
        for name in FILES: (scratch/name).chmod(0o400)
        sync_dir(scratch)
        scratch.chmod(0o500)
        os.rename(scratch,root/"bundle")
        sync_dir(root)
    except BaseException:
        if scratch.exists():
            scratch.chmod(0o700)
            shutil.rmtree(scratch)
        raise
    return {"schema":SCHEMA,"run":d["run"],"role":d["role"],"until":d["until"],"state":"ready","provider_queries":0}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",required=True,type=Path)
    p.add_argument("--run",required=True)
    p.add_argument("--role",choices=("proxy","worker"),required=True)
    p.add_argument("--until",required=True,type=int)
    p.add_argument("--ca-sha256",required=True)
    p.add_argument("--leaf-sha256",required=True)
    p.add_argument("--peer",required=True)
    a=p.parse_args()
    d={"schema":SCHEMA,"run":a.run,"role":a.role,"until":a.until,"ca_sha256":a.ca_sha256,
       "leaf_sha256":a.leaf_sha256,"peer":a.peer}
    try:
        result=materialize(sys.stdin.buffer.read(MAX_RAW+1),d,a.root)
    except Exception:
        raise SystemExit("Fixture package rejected; review private destination") from None
    print(encode(result))


if __name__=="__main__": main()

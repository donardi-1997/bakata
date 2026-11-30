"""One-shot local MKT projection publication; Linux, no network."""
import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import secrets

from .experiment_ledger import ExperimentLedger
from .marketing_attribution import _object, _constant, _record
from .marketing_center import export, encode, MAX_BYTES, MAX_CONFIG_BYTES
from .operational_publish import regular

NAME="marketing.json"


def publish(ledger,config,directory):
    _record(config,{"metrics_batch","attribution","policy"})
    directory=Path(directory)
    if not directory.is_absolute():
        raise ValueError("Absolute view directory required")
    fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    lock=None
    tmp=None
    try:
        s=os.fstat(fd)
        if s.st_uid!=os.geteuid() or s.st_mode&0o027:
            raise ValueError("Unsafe view directory")
        lock=os.open(".publish.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,0o600,dir_fd=fd)
        regular(lock)
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        result=export(ledger,**config)
        raw=encode(result).encode("ascii")
        try:
            prior=os.open(NAME,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=fd)
        except FileNotFoundError:
            prior=None
        if prior is not None:
            with os.fdopen(prior,"rb") as f:
                st=regular(f.fileno())
                if not 0<st.st_size<=MAX_BYTES:
                    raise ValueError("Invalid previous projection size")
                old=json.loads(f.read(MAX_BYTES+1),object_pairs_hook=_object,parse_constant=_constant)
            if (old["schema"]!=result["schema"] or old["archive_ref"]!=result["archive_ref"] or
                    old["experiment_ref"]!=result["experiment_ref"] or
                    old["ledger_revision"]>result["ledger_revision"] or old["as_of"]>result["as_of"] or
                    (old["ledger_revision"]==result["ledger_revision"] and
                     old["ledger_head_sha256"]!=result["ledger_head_sha256"])):
                raise ValueError("Publication rollback or scope change")
        tmp=".view-"+secrets.token_hex(16)
        out=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=fd)
        with os.fdopen(out,"wb") as f:
            f.write(raw)
            f.flush()
            os.fchmod(f.fileno(),0o640)
            os.fsync(f.fileno())
        os.replace(tmp,NAME,src_dir_fd=fd,dst_dir_fd=fd)
        tmp=None
        os.fsync(fd)
        return {"status":"published","ledger_revision":result["ledger_revision"]}
    finally:
        if tmp is not None:
            try: os.unlink(tmp,dir_fd=fd)
            except FileNotFoundError: pass
        if lock is not None: os.close(lock)
        os.close(fd)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ledger",required=True,type=Path)
    p.add_argument("--archive-ref",required=True)
    p.add_argument("--config",required=True,type=Path)
    p.add_argument("--directory",required=True,type=Path)
    args=p.parse_args()
    os.umask(0o077)
    try:
        directory=args.directory.resolve(strict=True)
        if any(x.resolve()==directory or directory in x.resolve().parents for x in (args.ledger,args.config)):
            raise ValueError("Private inputs cannot be mounted into WordPress")
        with args.config.open("rb") as f:
            raw=f.read(MAX_CONFIG_BYTES+1)
        if not 0<len(raw)<=MAX_CONFIG_BYTES:
            raise ValueError("Invalid config size")
        config=json.loads(raw.decode("utf-8"),object_pairs_hook=_object,parse_constant=_constant)
        with closing(ExperimentLedger(args.ledger,archive_ref=args.archive_ref)) as ledger:
            result=publish(ledger,config,directory)
        print(json.dumps(result))
    except Exception:
        p.exit(1,"Marketing publication blocked; review private inputs and scope.\n")


if __name__=="__main__":
    main()

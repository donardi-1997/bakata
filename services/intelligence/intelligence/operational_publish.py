"""One-shot private publication of the ICO view. Linux local filesystem only."""
import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import secrets
import stat

from .experiment_ledger import ExperimentLedger
from .operational_center import export, encode, MAX_BYTES
from .operational_evaluation import MAX_CONFIG_BYTES
from .operational_scheduler import unique_object

NAME="operational.json"


def regular(fd):
    s=os.fstat(fd)
    if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=os.geteuid() or s.st_mode&0o027:
        raise ValueError("Unsafe publisher file")
    return s


def publish(ledger,config,directory):
    """Publish a complete snapshot or leave the previous view untouched."""
    directory=Path(directory)
    if not directory.is_absolute():
        raise ValueError("Absolute private view directory required")
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC
    fd=os.open(directory,flags)
    lock=None
    tmp=None
    try:
        s=os.fstat(fd)
        if s.st_uid!=os.geteuid() or s.st_mode&0o027:
            raise ValueError("View directory must be owned by publisher, not group/world writable")
        lock=os.open(".publish.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,0o600,dir_fd=fd)
        regular(lock)
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        result=export(ledger,config)
        raw=encode(result).encode("ascii")
        # Detect common accidental archive rollback/scope replacement; not a
        # signature or protection against privileged modification.
        try:
            prior=os.open(NAME,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=fd)
        except FileNotFoundError:
            prior=None
        if prior is not None:
            with os.fdopen(prior,"rb") as f:
                st=regular(f.fileno())
                if not 0<st.st_size<=MAX_BYTES:
                    raise ValueError("Invalid previous projection size")
                old=json.loads(f.read(MAX_BYTES+1),object_pairs_hook=unique_object)
            if (old["archive_ref"]!=result["archive_ref"] or old["revision"]>result["revision"]
                or old["as_of"]>result["as_of"] or (old["revision"]==result["revision"] and
                    old["head_sha256"]!=result["head_sha256"])):
                raise ValueError("Published view would roll back or change archive")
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
        return {"status":"published","revision":result["revision"]}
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
        # Never expose source files in the directory mounted by WordPress.
        directory=args.directory.resolve(strict=True)
        if any(x.resolve()==directory or directory in x.resolve().parents for x in (args.ledger,args.config)):
            raise ValueError("Private input must be outside publication directory")
        with args.config.open("rb") as f:
            raw=f.read(MAX_CONFIG_BYTES+1)
        if not 0<len(raw)<=MAX_CONFIG_BYTES:
            raise ValueError("Invalid config size")
        config=json.loads(raw,object_pairs_hook=unique_object)
        with closing(ExperimentLedger(args.ledger,archive_ref=args.archive_ref)) as ledger:
            result=publish(ledger,config,args.directory)
        print(json.dumps(result))
    except Exception:
        p.exit(1,"Operational publication blocked; inspect private source, permissions and freshness.\n")


if __name__=="__main__":
    main()

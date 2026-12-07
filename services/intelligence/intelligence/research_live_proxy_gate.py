"""Root-owned, one-shot publication of the guarded proxy startup marker.

The caller owns the exclusive lifecycle lock and exact runtime binding.
No Docker start, live grant, credential access, or network request here.
"""
import os
from pathlib import Path
import time

from .research_live_launcher import RuntimeBinding, _private_path
from .research_live_recovery import _sync_directory


def prepare_gate(binding):
    if os.geteuid()!=0 or type(binding) is not RuntimeBinding:
        raise ValueError("Trusted exact runtime required")
    _private_path(binding.root,directory=True,uid=0,gid=0,mode=0o700)
    path=binding.root/"proxy-gate"
    path.mkdir(mode=0o755)
    path.chmod(0o755)
    _sync_directory(binding.root)
    return path


def publish_gate(binding,*,verify_runtime,clock=time.time):
    """Publish once, only after exact runtime checks; retain ambiguous claims."""
    if os.geteuid()!=0 or type(binding) is not RuntimeBinding or clock()>=binding.until:
        raise ValueError("Current trusted runtime required")
    _private_path(binding.root,directory=True,uid=0,gid=0,mode=0o700)
    path=binding.root/"proxy-gate"
    _private_path(path,directory=True,uid=0,gid=0,mode=0o755)
    info=path.lstat()
    directory=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        opened=os.fstat(directory)
        if (opened.st_dev,opened.st_ino)!=(info.st_dev,info.st_ino) or os.listdir(directory):
            raise ValueError("Gate already consumed or uncertain")
        if verify_runtime() is not True or clock()>=binding.until:
            raise ValueError("Proxy runtime admission unverified")
        fd=os.open("pending",os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,
                   0o400,dir_fd=directory)
        with os.fdopen(fd,"wb") as f:
            f.write(f"{binding.run} {binding.until}\n".encode("ascii"))
            f.flush()
            os.fchmod(f.fileno(),0o444)
            os.fsync(f.fileno())
        os.fsync(directory)
        # Only the exclusive trusted lifecycle owner can write here.
        # A partial pending marker blocks replay; never delete it to retry.
        if clock()>=binding.until or os.listdir(directory)!=["pending"]:
            raise ValueError("Gate expired or changed")
        # Atomic publication under the root-owned directory and lifecycle lock.
        os.rename("pending","ready",src_dir_fd=directory,dst_dir_fd=directory)
        os.fsync(directory)
        return path/"ready"
    finally:
        os.close(directory)

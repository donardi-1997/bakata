"""First-release MU bridge custody and stopped enrollment candidate.

No CLI, policy creation, Docker start/stop, fence opening or recovery dispatch.
An independently reviewed, root-private policy authorizes the exact bytes,
volume, descriptor, original MU inventory and ownership remediation.
The caller must arrange a closed, durable maintenance fence and a stopped
WordPress container. A failure must leave both in place for reconciliation.
This changes only three ownership records and two new files (plus their
companion directory); never recursively chown a volume or alter a release.
"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

import bakata_c1_application_evidence as app
import bakata_c1_backup_evidence as backup
import bakata_c1_host_containment as host
import bakata_c1_swap_journal as j
import bakata_c1_writer_containment as writers
import bakata_prod_release_executor as outer
import bakata_prod_upstream as up
from bakata_c1_descriptor import require_boot_clear
from bakata_c1_access_fence import AccessFence
from bakata_c1_native_backend import NativeBackend

POLICY = Path("/etc/bakata-commerce/first-release-bridge.json")
STAGE = Path("/etc/bakata-commerce/first-release-bridge-stage")
SCHEMA = "bakata-c1-first-release-bridge-v1"
VOLUME = "bakata-recovery-wp-data-v3-20261208"
ROOT = Path("/var/lib/docker/volumes") / VOLUME / "_data"
LOADER = "000-bakata-c1-first-release.php"
COMPANION_DIR = "bakata-c1-bridge"
GUARD = COMPANION_DIR + "/guard.php"
LOADER_SHA = "d9fc06456788704d7d2711bb3d38d2c736b6cf40d8230edb4279227ab73fa47c"
GUARD_SHA = "b01094e9a84ef3a20ded8d76e8ff71b303d0529e042a3b092fa20671363dbb79"
ROOT_UID = 0
PHP_UID = 33
MAX_FILES = 128
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def metadata(path, *, directory=False, allowed=(0,), mode=None):
    s = path.lstat()
    j.require((stat.S_ISDIR(s.st_mode) if directory else
               stat.S_ISREG(s.st_mode) and s.st_nlink == 1)
              and s.st_uid in allowed and s.st_gid == s.st_uid
              and not s.st_mode & 0o7022
              and (mode is None or stat.S_IMODE(s.st_mode)==mode),
              "c1-bridge-unsafe-custody")
    return s


def read_file(path, *, allowed=(0,), mode=0o644):
    before=metadata(path,allowed=allowed,mode=mode)
    j.require(0 < before.st_size <= host.MAX_FILE,"c1-bridge-file-size")
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,"rb") as stream:
        s=os.fstat(stream.fileno())
        j.require((s.st_dev,s.st_ino,s.st_uid,s.st_gid,s.st_mode,s.st_size,s.st_nlink)==
                  (before.st_dev,before.st_ino,before.st_uid,before.st_gid,before.st_mode,before.st_size,before.st_nlink),
                  "c1-bridge-file-drift")
        raw=stream.read(host.MAX_FILE+1)
    j.require(len(raw)==before.st_size,"c1-bridge-file-drift")
    return raw


def tree(mu):
    """Bounded complete inventory, including nested files and directories."""
    metadata(mu,directory=True,allowed=(ROOT_UID,),mode=0o755)
    result={}
    def visit(directory,depth):
        j.require(depth<=4,"c1-bridge-mu-depth")
        for p in sorted(directory.iterdir()):
            j.require(NAME.fullmatch(p.name) and len(result)<MAX_FILES,
                      "c1-bridge-mu-inventory-invalid")
            name=p.relative_to(mu).as_posix()
            s=p.lstat()
            if stat.S_ISDIR(s.st_mode):
                metadata(p,directory=True,allowed=(ROOT_UID,),mode=0o755)
                result[name]={"type":"directory"}
                visit(p,depth+1)
            else:
                raw=read_file(p,allowed=(ROOT_UID,))
                result[name]={"type":"file","sha256":sha(raw)}
    visit(mu,0)
    return result


def validate_policy(value, prepared):
    j.validate(prepared)
    j.require(type(value) is dict and set(value)=={
        "schema","host","review","prepared","backup","config_sha256","loader_sha256",
        "guard_sha256","existing_mu","allow_custody_remediation"
    } and value["schema"]==SCHEMA and value["host"]==up.HOST
        and isinstance(value["review"],str) and bool(value["review"].strip())
        and prepared["phase"]=="prepared" and value["prepared"]==prepared
        and value["allow_custody_remediation"] is True
        and j.is_id(value["config_sha256"]) and value["loader_sha256"]==LOADER_SHA
        and value["guard_sha256"]==GUARD_SHA,"c1-bridge-policy-invalid")
    b=value["backup"]
    j.require(type(b) is dict and set(b)=={"name","manifest_sha256","receipt_sha256"}
              and isinstance(b["name"],str) and outer._stamp(b["name"]) is not None
              and j.is_id(b["manifest_sha256"]) and j.is_id(b["receipt_sha256"]),
              "c1-bridge-backup-policy-invalid")
    existing=value["existing_mu"]
    j.require(type(existing) is dict and len(existing)<=MAX_FILES-3,
              "c1-bridge-mu-policy-invalid")
    for name,row in existing.items():
        parts=name.split("/") if isinstance(name,str) else []
        j.require(bool(parts) and len(parts)<=5 and all(NAME.fullmatch(p) for p in parts)
                  and parts[0] not in (LOADER,COMPANION_DIR)
                  and (len(parts)>1 or not name.endswith(".php") or name>LOADER)
                  and type(row) is dict and (row=={"type":"directory"} or
                    (set(row)=={"type","sha256"} and row["type"]=="file" and j.is_id(row["sha256"]))),
                  "c1-bridge-mu-policy-invalid")
    return value


def expected_tree(policy):
    return dict(policy["existing_mu"],**{
        COMPANION_DIR:{"type":"directory"},
        GUARD:{"type":"file","sha256":GUARD_SHA},
        LOADER:{"type":"file","sha256":policy["loader_sha256"]}
    })


def verify_ancestors(root):
    for path in root.parents:
        metadata(path,directory=True,allowed=(ROOT_UID,))


def inspect_layout(root, policy, *, installed=False):
    """Do not treat root-owned MU files below PHP-writable parents as safe."""
    allowed=(ROOT_UID,) if installed else (ROOT_UID,PHP_UID)
    verify_ancestors(root)
    for path in (root,root/"wp-content"):
        metadata(path,directory=True,allowed=allowed,mode=0o755)
    raw=read_file(root/"wp-config.php",allowed=allowed)
    j.require(sha(raw)==policy["config_sha256"],"c1-bridge-config-drift")
    mu=root/"wp-content/mu-plugins"
    actual=tree(mu)
    target=expected_tree(policy)
    if installed:
        j.require(actual==target,"c1-bridge-installed-tree-drift")
    else:
        # Only an exact existing tree plus a prefix of the enrollment is legal.
        # Partial installations are never claimed as protected runtime evidence.
        j.require(all(actual.get(k)==v for k,v in policy["existing_mu"].items())
                  and all(target.get(k)==v for k,v in actual.items())
                  and (LOADER not in actual or actual==target),
                  "c1-bridge-mu-tree-drift")
    return actual


def fsync_directory(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def harden(path, *, directory=False):
    mode=0o755 if directory else 0o644
    s=metadata(path,directory=directory,allowed=(ROOT_UID,PHP_UID),mode=mode)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|(os.O_DIRECTORY if directory else 0))
    try:
        actual=os.fstat(fd)
        j.require((actual.st_dev,actual.st_ino,actual.st_uid,actual.st_gid,actual.st_mode)==
                  (s.st_dev,s.st_ino,s.st_uid,s.st_gid,s.st_mode),"c1-bridge-ownership-drift")
        if actual.st_uid!=ROOT_UID:
            os.fchown(fd,ROOT_UID,ROOT_UID)
        os.fsync(fd)
    finally:
        os.close(fd)
    metadata(path,directory=directory,allowed=(ROOT_UID,),mode=mode)
    fsync_directory(path.parent)


def publish(path, raw, pin):
    """Atomic no-overwrite publication. Unknown partial bytes fail closed."""
    j.require(sha(raw)==pin,"c1-bridge-stage-drift")
    if os.path.lexists(path):
        j.require(sha(read_file(path,allowed=(ROOT_UID,)))==pin,"c1-bridge-existing-file-drift")
        return
    fd,tmp=tempfile.mkstemp(prefix=".c1-enroll-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as stream:
            os.fchmod(stream.fileno(),0o644)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        # link fails rather than replacing an unexpected existing file.
        os.link(tmp,path,follow_symlinks=False)
        os.unlink(tmp)
        fsync_directory(path.parent)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)
            fsync_directory(path.parent)


def enroll_files(root, policy, loader, guard):
    j.require(sha(loader)==policy["loader_sha256"] and sha(guard)==GUARD_SHA,
              "c1-bridge-stage-drift")
    inspect_layout(root,policy)
    harden(root,directory=True)
    harden(root/"wp-content",directory=True)
    harden(root/"wp-config.php")
    mu=root/"wp-content/mu-plugins"
    directory=mu/COMPANION_DIR
    if not os.path.lexists(directory):
        directory.mkdir(mode=0o755)
        # Caller may have a restrictive umask.
        os.chmod(directory,0o755,follow_symlinks=False)
        fsync_directory(mu)
    metadata(directory,directory=True,allowed=(ROOT_UID,),mode=0o755)
    publish(mu/GUARD,guard,GUARD_SHA)
    # Loader last, after its companion and all ancestor custody.
    publish(mu/LOADER,loader,policy["loader_sha256"])
    inspect_layout(root,policy,installed=True)


def stopped_scope(backend, prepared):
    data=backend.inventory(prepared)
    identity=prepared["old_policy"]["wordpress_id"]
    j.require(data["slots"]=={"canonical":identity,"previous":None,"next":None}
              and data["pointer_release"]==prepared["old_release"]
              and data["policy"]==prepared["old_policy"]
              and data["database_id"]==prepared["database_id"],
              "c1-bridge-runtime-binding")
    info=backend.one("container",identity)
    j.require(info["Id"]==identity and info["State"]["Running"] is False
              and info["State"]["Restarting"] is False,"c1-bridge-wordpress-not-stopped")
    mounts=[m for m in info["Mounts"] if m["Destination"]=="/var/www/html"]
    j.require(len(mounts)==1 and mounts[0]["Type"]=="volume"
              and mounts[0]["Name"]==VOLUME and mounts[0]["Source"]==str(ROOT)
              and mounts[0]["RW"] is True,"c1-bridge-volume-binding")
    volume=backend.one("volume",VOLUME)
    j.require(volume["Name"]==VOLUME and volume["Driver"]=="local"
              and volume["Mountpoint"]==str(ROOT) and volume.get("Options") in ({},None),
              "c1-bridge-volume-driver")


def enroll_stopped(*, prepared):
    """No independent maintenance entrypoint: caller arranges stop/fence.

    Require fresh restored backup, exact reviewed descriptor and staged bytes.
    Never start WordPress or reopen access, including on success.
    """
    j.require(os.geteuid()==0 and Path("/proc/sys/kernel/hostname").read_text().strip()==up.HOST,
              "c1-bridge-wrong-host")
    j.require(outer.LOCK.is_file() and not outer.LOCK.is_symlink(),
              "c1-bridge-lock-unavailable")
    with outer.operations_lock():
        raw=host.read_private(POLICY,private=True)
        policy=validate_policy(json.loads(raw,object_pairs_hook=j.unique),prepared)
        ledger=j.Journal()
        fence=AccessFence(ledger)
        backend=NativeBackend()
        j.require(ledger.read() is None and not os.path.lexists(outer.MARKER)
                  and not os.path.lexists(ledger.path.parent/"initial-activation.json"),
                  "c1-bridge-concurrent-transaction")
        j.require(outer.activation_state(outer.ACTIVATION)=="active",
                  "c1-bridge-existing-runtime-required")
        require_boot_clear(ledger=ledger,outer_path=backend.outer_path,marker=outer.MARKER,
                           policy_present=True,current=backend.current.resolve(strict=True))
        def verify_stopped():
            j.require(host.read_private(POLICY,private=True)==raw,"c1-bridge-policy-drift")
            host.verify_host()
            fence.verify_closed(prepared["transaction"])
            stopped_scope(backend,prepared)
            writers.verify(prepared,backend)
        verify_stopped()
        for name in (prepared["old_release"],prepared["new_release"]):
            outer.verify_release(up.RELEASES/name)
        old=up.RELEASES/prepared["old_release"]/app.GUARD
        new=up.RELEASES/prepared["new_release"]/app.GUARD
        j.require(not os.path.lexists(old) and sha(host.read_private(new))==GUARD_SHA,
                  "c1-bridge-first-release-binding")
        b=policy["backup"]
        backup.verify(b["name"],b["manifest_sha256"],b["receipt_sha256"],
                      now=dt.datetime.now(dt.timezone.utc),fresh=True)
        loader=host.read_private(STAGE/"loader.php",private=True)
        guard=host.read_private(STAGE/"guard.php",private=True)
        verify_stopped()
        enroll_files(ROOT,policy,loader,guard)
        verify_stopped()
        inspect_layout(ROOT,policy,installed=True)
        return {"state":"bridge-files-enrolled-wordpress-stopped",
                "transaction":prepared["transaction"],"access":"closed",
                "deployment_authorized":False,"activation_authorized":False}

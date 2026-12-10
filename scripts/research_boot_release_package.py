#!/usr/bin/env python3
"""Commit-bound boot recovery package and filesystem-only install rehearsal.

Never writes live system directories or calls systemctl/Docker. The release
is versioned separately from the existing research runtime. Real installation
and enabling require a separate reviewed host transaction.
"""
import argparse
import ast
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tempfile
import zipfile

MODULES="services/intelligence/intelligence/"
UNITS="infra/research-worker/systemd/"
# The legacy live-pilot recovery unit is retired for the effective host (A1).
NAMES=("bakata-guarded-boot-stop.service","bakata-live-egress-stop.service",
       "bakata-guarded-boot-recovery.service")
SCRIPTS=("research_live_guarded_service.py","research_live_staged_service.py","research_live_pki.py")
ROOT="/opt/bakata/research-boot/releases/"
SHA=re.compile(r"[0-9a-f]{40}")
MAX=8*1024*1024


def sha(raw):return hashlib.sha256(raw).hexdigest()


def git(*args):
    return subprocess.check_output(["git",*args],timeout=20)


def collect_modules(commit, module_names, script_names):
    if not SHA.fullmatch(commit) or git("rev-parse",commit+"^{commit}").decode().strip()!=commit:
        raise ValueError("Exact commit required")
    files={}
    # Include transitive package-local imports, including function-local imports.
    queue=[MODULES+n+".py" for n in module_names]
    queue += ["scripts/"+s for s in script_names]
    available=set(git("ls-tree","-r","--name-only",commit,"services/intelligence/intelligence","scripts").decode().splitlines())
    while queue:
        path=queue.pop()
        if path in files:continue
        if path not in available:raise ValueError("Missing local module: "+path)
        raw=git("show",commit+":"+path)
        tree=ast.parse(raw,filename=path)
        files[path]=raw
        for node in ast.walk(tree):
            if isinstance(node,ast.ImportFrom):
                mod=node.module or ""
                if node.level:
                    if node.level!=1 or not path.startswith(MODULES):raise ValueError("Unsupported local package import")
                    if mod:queue.append(MODULES+mod.replace(".","/")+".py")
                    else:queue.extend(MODULES+x.name+".py" for x in node.names)
                elif mod.startswith("intelligence."):
                    queue.append(MODULES+mod.removeprefix("intelligence.").replace(".","/")+".py")
                elif mod=="intelligence":
                    queue.extend(MODULES+x.name+".py" for x in node.names)
                elif "scripts/"+mod+".py" in available:queue.append("scripts/"+mod+".py")
            elif isinstance(node,ast.Import):
                for item in node.names:
                    mod=item.name
                    if mod.startswith("intelligence."):queue.append(MODULES+mod.removeprefix("intelligence.").replace(".","/")+".py")
                    elif "scripts/"+mod+".py" in available:queue.append("scripts/"+mod+".py")
    return files


def collect(commit):
    files=collect_modules(commit, ("__init__","research_live_guarded_boot_stop",
                                     "research_live_stop","research_live_recovery","research_live_historical_stop"),
                          SCRIPTS)
    result={"release/"+path:raw for path,raw in files.items()}
    for name in NAMES:
        raw=git("show",commit+":"+UNITS+name)
        # Preserve state paths and all dependency/security directives.
        raw=raw.replace(b"/opt/bakata/research", (ROOT+commit).encode())
        result["units/"+name]=raw
    return result


def pack(commit):
    files=collect(commit)
    manifest={"schema":"bakata-boot-release-v1","commit":commit,
              "files":{path:sha(raw) for path,raw in sorted(files.items())}}
    files["manifest.json"]=json.dumps(manifest,sort_keys=True,separators=(",",":")).encode()+b"\n"
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w",compression=zipfile.ZIP_STORED) as z:
        for path,raw in sorted(files.items()):
            entry=zipfile.ZipInfo(path,date_time=(1980,1,1,0,0,0))
            entry.create_system=3
            entry.external_attr=(stat.S_IFREG|0o600)<<16
            z.writestr(entry,raw)
    return stream.getvalue()


def verify(raw,commit,expected):
    if not SHA.fullmatch(commit) or sha(raw)!=expected or len(raw)>MAX:
        raise ValueError("Package digest/commit mismatch")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        entries=z.infolist()
        if len(entries)>180 or len({e.filename for e in entries})!=len(entries) or sum(e.file_size for e in entries)>MAX:
            raise ValueError("Invalid package inventory")
        files={}
        for e in entries:
            path=e.filename
            if (not re.fullmatch(r"[A-Za-z0-9_./-]+",path) or any(p in ("",".","..") for p in path.split("/"))
                    or stat.S_IFMT(e.external_attr>>16)!=stat.S_IFREG):
                raise ValueError("Invalid package path")
            files[path]=z.read(e)
    manifest=json.loads(files.pop("manifest.json"))
    if manifest!={"schema":"bakata-boot-release-v1","commit":commit,"files":{p:sha(v) for p,v in files.items()}}:
        raise ValueError("Manifest mismatch")
    if {p for p in files if p.startswith("units/")}!={"units/"+n for n in NAMES}:
        raise ValueError("Unit scope mismatch")
    for p in files:
        if not (p.startswith("release/"+MODULES) and p.endswith(".py") or p in {"release/scripts/"+n for n in SCRIPTS} or p in {"units/"+n for n in NAMES}):
            raise ValueError("Unapproved package file")
    if files!=collect(commit):raise ValueError("Content differs from reviewed Git commit")
    return files


def syncdir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:os.fsync(fd)
    finally:os.close(fd)


def atomic(path,raw,mode):
    path.parent.mkdir(parents=True,exist_ok=True)
    if path.parent.resolve()!=path.parent or path.is_symlink():raise ValueError("Unexpected filesystem link")
    fd,temp=tempfile.mkstemp(prefix=".bk-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f:
            os.fchmod(f.fileno(),mode)
            f.write(raw);f.flush();os.fsync(f.fileno())
        os.replace(temp,path)
        syncdir(path.parent)
    finally:
        Path(temp).unlink(missing_ok=True)


def snapshot(path):
    try:s=path.lstat()
    except FileNotFoundError:return None
    if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or path.resolve()!=path or s.st_size>MAX:
        raise ValueError("Unexpected prior unit")
    return {"hex":path.read_bytes().hex(),"mode":stat.S_IMODE(s.st_mode)}


def install_fixture(root,files,commit,fail_after=None):
    # Only called with a fresh TemporaryDirectory owned by rehearsal().
    release=root/ROOT.lstrip("/")/commit
    units=root/"etc/systemd/system"
    journal=root/"transaction.json"
    if release.exists() or journal.exists():raise ValueError("Existing transaction")
    previous={name:snapshot(units/name) for name in NAMES}
    candidate={name:{"hex":files["units/"+name].hex(),"mode":0o644} for name in NAMES}
    atomic(journal,json.dumps({"previous":previous,"candidate":candidate},sort_keys=True).encode(),0o600)
    for path,raw in sorted(files.items()):
        if path.startswith("release/"):atomic(release/path.removeprefix("release/"),raw,0o400)
    for i,name in enumerate(NAMES,1):
        if snapshot(units/name)!=previous[name]:raise ValueError("Unit drift before installation")
        atomic(units/name,files["units/"+name],0o644)
        if fail_after==i:raise RuntimeError("Injected partial install")
    return release


def rollback_fixture(root):
    units=root/"etc/systemd/system"
    data=json.loads((root/"transaction.json").read_text())
    # First check every unit: never overwrite unrelated post-install changes.
    for name in NAMES:
        if snapshot(units/name) not in (data["previous"][name],data["candidate"][name]):
            raise ValueError("Rollback refused: unit drift")
    for name in NAMES:
        path=units/name
        prior=data["previous"][name]
        if prior is None:
            path.unlink(missing_ok=True)
            syncdir(path.parent)
        else:atomic(path,bytes.fromhex(prior["hex"]),prior["mode"])
    assert all(snapshot(units/n)==data["previous"][n] for n in NAMES)
    # Retain release and journal as evidence; do not touch firewall/state/links.


def rehearsal(files,commit):
    for fail in (None,*range(1,len(NAMES)+1)):
        with tempfile.TemporaryDirectory(prefix="bk-boot-package-") as temp:
            root=Path(temp).resolve()
            units=root/"etc/systemd/system"
            old=units/NAMES[-1]
            atomic(old,b"legacy recovery fixture\n",0o640)
            marker=root/"var/lib/bakata-research/ledger"
            atomic(marker,b"preserve",0o600)
            unrelated=units/"commercial.service"
            atomic(unrelated,b"store fixture",0o644)
            # Existing activation link must be untouched throughout.
            link=units/"multi-user.target.wants"/NAMES[-1]
            link.parent.mkdir()
            link.symlink_to(old)
            try:
                release=install_fixture(root,files,commit,fail)
            except RuntimeError:
                if fail is None:raise
            else:
                if fail is not None:raise AssertionError("Fault not injected")
                env={"PATH":"/usr/bin:/bin","PYTHONPATH":str(release/"services/intelligence")+":"+str(release/"scripts"),
                     "PYTHONDONTWRITEBYTECODE":"1"}
                subprocess.run(["/usr/bin/python3","-c",
                    "import intelligence.research_live_guarded_boot_stop, intelligence.research_live_stop, intelligence.research_live_recovery, research_live_guarded_service"],
                    env=env,check=True,timeout=15,cwd=release)
                # Unknown unit drift must block ALL rollback writes.
                atomic(units/NAMES[0],b"unknown mutation",0o644)
                before={n:snapshot(units/n) for n in NAMES}
                try:rollback_fixture(root)
                except ValueError:pass
                else:raise AssertionError("Rollback accepted drift")
                assert before=={n:snapshot(units/n) for n in NAMES}
                atomic(units/NAMES[0],files["units/"+NAMES[0]],0o644)
            rollback_fixture(root)
            rollback_fixture(root)
            assert old.read_bytes()==b"legacy recovery fixture\n" and stat.S_IMODE(old.stat().st_mode)==0o640
            assert all(not (units/n).exists() for n in NAMES[:-1])
            assert marker.read_bytes()==b"preserve" and unrelated.read_bytes()==b"store fixture"
            assert link.is_symlink() and os.readlink(link)==str(old)
            print("BOOT_PACKAGE_ROLLBACK_PASS",fail,flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--commit",required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    raw=pack(args.commit)
    assert raw==pack(args.commit)
    expected=sha(raw)
    files=verify(raw,args.commit,expected)
    try:verify(raw+b"x",args.commit,expected)
    except ValueError:pass
    else:raise AssertionError("Tampering accepted")
    rehearsal(files,args.commit)
    with args.output.open("xb") as f:f.write(raw)
    print(json.dumps({"state":"BOOT_RELEASE_PACKAGE_REHEARSAL_PASS","commit":args.commit,
                      "sha256":expected,"files":len(files),"bytes":len(raw)},sort_keys=True))


if __name__=="__main__":main()

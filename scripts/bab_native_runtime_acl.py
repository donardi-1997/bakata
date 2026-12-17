"""Read-only runtime ACL target enumeration; no launch authority."""
import os
from pathlib import Path
import stat
import bab_native_trust as trust

MAX_PATHS=60000

def targets(interpreter):
    exe=trust.absolute(str(interpreter))
    if exe.name.lower()!="python.exe":
        raise ValueError("explicit Python executable required")
    trust.checked_file(exe)
    root=exe.parent
    paths=set()
    def add(path):
        paths.add(path)
        if len(paths)>MAX_PATHS:
            raise ValueError("runtime ACL path limit exceeded")
    def fail(error):
        raise error
    for directory,dirs,files in os.walk(root,followlinks=False,onerror=fail):
        current=trust.absolute(str(directory))
        if not stat.S_ISDIR(current.lstat().st_mode):
            raise ValueError("unsafe runtime directory")
        add(current)
        for name in dirs:
            child=trust.absolute(str(current/name))
            if not stat.S_ISDIR(child.lstat().st_mode):
                raise ValueError("unsafe runtime directory")
            add(child)
        for name in files:
            child,_=trust.checked_file(current/name)
            add(child)
    if exe not in paths:
        raise ValueError("interpreter absent from runtime")
    return tuple(sorted(paths,key=str))

def inspect(interpreter, *, inspect_path):
    """Inspect each target and ancestor using an explicit read-only verifier."""
    before=targets(interpreter)
    root=trust.absolute(str(interpreter)).parent
    ancestors=tuple(root.parents)
    for path in ancestors:
        inspect_path(path,ancestor=True)
    for path in before:
        inspect_path(path,ancestor=False)
    if targets(interpreter)!=before:
        raise ValueError("runtime ACL target set changed")
    return {"status":"runtime-acl-targets-inspected",
            "checked":len(before)+len(ancestors),
            "execution_authorized":False}

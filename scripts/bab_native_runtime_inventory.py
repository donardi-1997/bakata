"""Read-only candidate inventory; not a trusted manifest or authorization."""
import argparse
import json
import os
from pathlib import Path
import stat
import bab_native_trust as trust

MAX_FILES = 50000

def inventory(interpreter, powershell):
    exe = trust.absolute(str(interpreter))
    shell = trust.absolute(str(powershell))
    if exe.name.lower() != "python.exe" or shell.name.lower() != "powershell.exe":
        raise ValueError("explicit runtime executables required")
    root = exe.parent
    files = {}
    def fail(error):
        raise error
    for directory, dirs, names in os.walk(root, followlinks=False, onerror=fail):
        for name in sorted(dirs):
            path = trust.absolute(str(Path(directory)/name))
            if not stat.S_ISDIR(path.lstat().st_mode):
                raise ValueError("unsafe runtime directory")
        for name in sorted(names):
            path = Path(directory)/name
            key = path.relative_to(root).as_posix()
            if len(files) >= MAX_FILES:
                raise ValueError("runtime inventory limit exceeded")
            files[key] = trust.digest(path)
    if exe.name not in files:
        raise ValueError("interpreter absent from inventory")
    return {"schema":"bab-native-runtime-inventory-v1",
            "runtime_root":str(root),"files":files,
            "powershell":str(shell),"powershell_sha256":trust.digest(shell),
            "execution_authorized":False,"status":"candidate-inventory"}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--interpreter",required=True)
    parser.add_argument("--powershell",required=True)
    args = parser.parse_args()
    try:
        report = inventory(args.interpreter,args.powershell)
    except (ValueError,OSError,RuntimeError) as exc:
        parser.exit(2,"inventory blocked: "+str(exc)+"\n")
    print(json.dumps(report,sort_keys=True,ensure_ascii=True))

if __name__ == "__main__":
    main()

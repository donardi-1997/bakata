"""Read-only custody path checks. Local hostile concurrent writers are not trusted."""
import os
from pathlib import Path
import stat


def check_path(path):
    path = Path(os.path.abspath(path))
    for component in (*reversed(path.parents), path):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & 1024):
            raise ValueError("linked custody path")
        if component != path and not stat.S_ISDIR(info.st_mode):
            raise ValueError("invalid custody ancestor")
    return path


def check_tree(root):
    root = check_path(root)
    if not root.is_dir():
        raise ValueError("missing custody root")
    for directory, dirs, files in os.walk(root, followlinks=False,
                                          onerror=lambda exc: (_ for _ in ()).throw(exc)):
        for name in dirs + files:
            path = check_path(Path(directory) / name)
            info = path.lstat()
            if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise ValueError("unsupported custody object")
            if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
                raise ValueError("linked custody file")
    return root

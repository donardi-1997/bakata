"""Candidate system binary identity evidence; never authorizes execution."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import re
import stat
import bbr_fs

COMPONENT = re.compile(r"(?:amd64|arm64|x86)_microsoft-windows-powershell-exe_31bf3856ad364e35_[0-9.]+_none_[0-9a-f]+",re.I)

def windows_directory():
    if os.name != "nt":
        raise ValueError("Windows required")
    buffer = ctypes.create_unicode_buffer(32768)
    size = ctypes.windll.kernel32.GetSystemWindowsDirectoryW(buffer,len(buffer))
    if not 0 < size < len(buffer):
        raise OSError("cannot resolve system Windows directory")
    return Path(buffer.value)

def inspect_aliases(path, aliases, *, windows):
    """Validate a complete alias inventory against file identity and link count."""
    path = bbr_fs.check_path(path)
    windows = bbr_fs.check_path(windows)
    expected = windows/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"
    if path != expected:
        raise ValueError("not system PowerShell")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 2:
        raise ValueError("unexpected system link count")
    aliases = [bbr_fs.check_path(p) for p in aliases]
    if len(aliases)!=2 or len(set(aliases))!=2 or expected not in aliases:
        raise ValueError("incomplete system alias inventory")
    other = next(p for p in aliases if p!=expected)
    relative = other.relative_to(windows)
    if (len(relative.parts)!=3 or relative.parts[0].lower()!="winsxs"
            or not COMPONENT.fullmatch(relative.parts[1])
            or relative.parts[2].lower()!="powershell.exe"):
        raise ValueError("unexpected system alias")
    for alias in aliases:
        current = alias.lstat()
        if (not stat.S_ISREG(current.st_mode) or current.st_nlink!=2
                or not os.path.samestat(info,current)):
            raise ValueError("system alias identity mismatch")
    return {"status":"system-alias-layout-verified",
            "aliases":sorted(str(p) for p in aliases),
            "execution_authorized":False}

def inspect(path):
    """Enumerate NTFS hardlinks using kernel APIs, not the candidate shell."""
    windows = windows_directory()
    path = bbr_fs.check_path(path)
    expected = windows/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"
    if path != expected:
        raise ValueError("not system PowerShell")
    kernel = ctypes.WinDLL("kernel32",use_last_error=True)
    first = kernel.FindFirstFileNameW
    first.argtypes = [wintypes.LPCWSTR,wintypes.DWORD,ctypes.POINTER(wintypes.DWORD),wintypes.LPWSTR]
    first.restype = wintypes.HANDLE
    nxt = kernel.FindNextFileNameW
    nxt.argtypes = [wintypes.HANDLE,ctypes.POINTER(wintypes.DWORD),wintypes.LPWSTR]
    nxt.restype = wintypes.BOOL
    close = kernel.FindClose
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    buffer = ctypes.create_unicode_buffer(32768)
    size = wintypes.DWORD(len(buffer))
    handle = first(str(path),0,ctypes.byref(size),buffer)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    aliases = []
    try:
        while True:
            name = buffer.value
            if not name.startswith("\\") or name.startswith("\\\\"):
                raise ValueError("unexpected volume-relative alias")
            aliases.append(Path(path.anchor)/name.lstrip("\\"))
            if len(aliases)>2:
                raise ValueError("unexpected extra system alias")
            size.value = len(buffer)
            if not nxt(handle,ctypes.byref(size),buffer):
                error = ctypes.get_last_error()
                if error != 38:
                    raise ctypes.WinError(error)
                break
    finally:
        close(handle)
    return inspect_aliases(path,aliases,windows=windows)

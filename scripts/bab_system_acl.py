"""Conservative native DACL inspection; no effective-access or launch authority."""
import ctypes as c
from ctypes import wintypes as w
import os
import struct
from pathlib import Path
import bab_system_powershell as system
import bbr_fs

TRUSTED={"S-1-5-18","S-1-5-32-544",
         "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"}
# Generic write/all, delete, write DAC/owner, file write/append,
# write EA/attributes, delete child, maximum allowed.
MUTABLE=0x520D0156

def check_ace(kind, flags, mask, sid, *, volume_root=False):
    if kind not in (0,1):
        raise ValueError("unsupported DACL ACE type")
    if flags & 8 or kind==1 or sid in TRUSTED:
        return
    forbidden=MUTABLE
    if volume_root and sid=="S-1-5-11":
        forbidden &= ~4
    if mask & forbidden:
        raise ValueError("untrusted mutable ACE: "+sid)

def inspect_path(path, *, volume_root=False):
    path=bbr_fs.check_path(path)
    adv=c.WinDLL("advapi32",use_last_error=True)
    kernel=c.WinDLL("kernel32",use_last_error=True)
    get=adv.GetNamedSecurityInfoW
    get.argtypes=[w.LPWSTR,w.DWORD,w.DWORD,c.POINTER(c.c_void_p),
                  c.c_void_p,c.POINTER(c.c_void_p),c.c_void_p,c.POINTER(c.c_void_p)]
    get.restype=w.DWORD
    free=kernel.LocalFree
    free.argtypes=[c.c_void_p]
    free.restype=c.c_void_p
    convert=adv.ConvertSidToStringSidW
    convert.argtypes=[c.c_void_p,c.POINTER(c.c_void_p)]
    convert.restype=w.BOOL
    def sid_string(ptr):
        result=c.c_void_p()
        if not ptr or not convert(ptr,c.byref(result)):
            raise ValueError("invalid security SID")
        try:
            return c.wstring_at(result)
        finally:
            free(result)
    owner,dacl,sd=c.c_void_p(),c.c_void_p(),c.c_void_p()
    result=get(str(path),1,5,c.byref(owner),None,c.byref(dacl),None,c.byref(sd))
    if result:
        raise OSError(result,"GetNamedSecurityInfoW failed")
    try:
        if not dacl or sid_string(owner) not in TRUSTED:
            raise ValueError("untrusted owner or null DACL")
        revision,_,size,count,_=struct.unpack("<BBHHH",c.string_at(dacl,8))
        if revision not in (2,4) or size<8:
            raise ValueError("invalid DACL")
        offset=8
        for _ in range(count):
            if offset+8>size:
                raise ValueError("truncated ACE")
            address=dacl.value+offset
            kind,flags,length,mask=struct.unpack("<BBHI",c.string_at(address,8))
            if length<16 or offset+length>size:
                raise ValueError("invalid ACE length")
            if kind not in (0,1):
                raise ValueError("unsupported DACL ACE type")
            sid_header=c.string_at(address+8,8)
            if sid_header[0]!=1 or 16+4*sid_header[1]>length:
                raise ValueError("invalid ACE SID")
            check_ace(kind,flags,mask,sid_string(address+8),volume_root=volume_root)
            offset+=length
    finally:
        free(sd)

def inspect(path):
    if os.name!="nt":
        raise ValueError("native Windows required")
    before=system.inspect(path)
    paths=set()
    for alias in before["aliases"]:
        leaf=Path(alias)
        paths.update((leaf,*leaf.parents))
    for target in sorted(paths,key=str):
        inspect_path(target,volume_root=target==Path(target.anchor))
    if system.inspect(path)!=before:
        raise ValueError("alias evidence changed during ACL inspection")
    return {"status":"system-alias-acl-verified","checked":len(paths),
            "execution_authorized":False}

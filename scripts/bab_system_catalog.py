"""Read-only catalog discovery; membership candidates are not signature proof."""
import ctypes as c
from ctypes import wintypes as w
import uuid
import bab_system_signature as signature
import bbr_fs
import os
import bab_system_powershell as system

class CATALOG_INFO(c.Structure):
    _fields_=[("cbStruct",w.DWORD),("wszCatalogFile",w.WCHAR*260)]

def inspect(path, *, verify_signature=False):
    if os.name!="nt":
        raise ValueError("native Windows required")
    import msvcrt
    before=system.inspect(path)
    dll=c.WinDLL("wintrust",use_last_error=True)
    acquire=dll.CryptCATAdminAcquireContext2
    acquire.argtypes=[c.POINTER(w.HANDLE),c.c_void_p,w.LPCWSTR,c.c_void_p,w.DWORD]
    acquire.restype=w.BOOL
    calc=dll.CryptCATAdminCalcHashFromFileHandle2
    calc.argtypes=[w.HANDLE,w.HANDLE,c.POINTER(w.DWORD),c.POINTER(c.c_ubyte),w.DWORD]
    calc.restype=w.BOOL
    enum=dll.CryptCATAdminEnumCatalogFromHash
    enum.argtypes=[w.HANDLE,c.POINTER(c.c_ubyte),w.DWORD,w.DWORD,c.POINTER(w.HANDLE)]
    enum.restype=w.HANDLE
    info=dll.CryptCATCatalogInfoFromContext
    info.argtypes=[w.HANDLE,c.POINTER(CATALOG_INFO),w.DWORD]
    info.restype=w.BOOL
    release=dll.CryptCATAdminReleaseCatalogContext
    release.argtypes=[w.HANDLE,w.HANDLE,w.DWORD]
    release.restype=w.BOOL
    close=dll.CryptCATAdminReleaseContext
    close.argtypes=[w.HANDLE,w.DWORD]
    close.restype=w.BOOL
    admin=w.HANDLE()
    if not acquire(c.byref(admin),None,"SHA256",None,0):
        raise c.WinError(c.get_last_error())
    try:
        with open(path,"rb") as stream:
            handle=w.HANDLE(msvcrt.get_osfhandle(stream.fileno()))
            size=w.DWORD()
            if not calc(admin,handle,c.byref(size),None,0) or not 0<size.value<=128:
                raise ValueError("catalog hash size unavailable")
            raw=(c.c_ubyte*size.value)()
            if not calc(admin,handle,c.byref(size),raw,0) or size.value!=32:
                raise ValueError("SHA256 catalog hash unavailable")
            catalog=enum(admin,raw,size.value,0,None)
            if not catalog:
                raise ValueError("SHA256 catalog candidate unavailable")
            try:
                record=CATALOG_INFO()
                record.cbStruct=c.sizeof(record)
                if not info(catalog,c.byref(record),0):
                    raise c.WinError(c.get_last_error())
                candidate=record.wszCatalogFile
                if not candidate:
                    raise ValueError("empty catalog path")
                if verify_signature:
                    fingerprint = verify_member(path, candidate, raw, size.value, handle, admin)
            finally:
                release(admin,catalog,0)
    finally:
        close(admin,0)
    if system.inspect(path)!=before:
        raise ValueError("system aliases changed")
    return {"status":"catalog-candidate-discovered","catalog":candidate,
            "member_hash":bytes(raw).hex(),"signature_verified":verify_signature,
            "signer_sha256":fingerprint if verify_signature else None,
            "execution_authorized":False}


class CATALOG_MEMBER(c.Structure):
    _fields_=[("cbStruct",w.DWORD),("dwCatalogVersion",w.DWORD),
              ("pcwszCatalogFilePath",w.LPCWSTR),("pcwszMemberTag",w.LPCWSTR),
              ("pcwszMemberFilePath",w.LPCWSTR),("hMemberFile",w.HANDLE),
              ("pbCalculatedFileHash",c.POINTER(c.c_ubyte)),
              ("cbCalculatedFileHash",w.DWORD),("pcCatalogContext",c.c_void_p),
              ("hCatAdmin",w.HANDLE)]

def verify_member(path, catalog, raw, size, handle, admin):
    catalog=bbr_fs.check_path(catalog)
    member=CATALOG_MEMBER()
    member.cbStruct=c.sizeof(member)
    member.pcwszCatalogFilePath=str(catalog)
    member.pcwszMemberTag=bytes(raw).hex().upper()
    member.pcwszMemberFilePath=str(path)
    member.hMemberFile=handle
    member.pbCalculatedFileHash=c.cast(raw,c.POINTER(c.c_ubyte))
    member.cbCalculatedFileHash=size
    member.hCatAdmin=admin
    action=signature.GUID.from_buffer_copy(uuid.UUID("00aac56b-cd44-11d0-8cc2-00c04fc295ee").bytes_le)
    data=signature.TRUST_DATA()
    data.cbStruct=c.sizeof(data)
    data.dwUIChoice=2
    data.fdwRevocationChecks=1
    data.dwUnionChoice=2
    data.pFile=c.cast(c.pointer(member),c.POINTER(signature.FILE_INFO))
    data.dwStateAction=1
    data.dwProvFlags=0x1000|0x80
    verify=c.WinDLL("wintrust",use_last_error=True).WinVerifyTrust
    verify.argtypes=[w.HWND,c.POINTER(signature.GUID),c.POINTER(signature.TRUST_DATA)]
    verify.restype=w.LONG
    try:
        result=verify(w.HWND(-1),c.byref(action),c.byref(data))
        if result!=0:
            raise ValueError("catalog trust rejected: 0x%08x"%(result&0xffffffff))
        return signature.signer_digest(data.hWVTStateData)
    finally:
        data.dwStateAction=2
        verify(w.HWND(-1),c.byref(action),c.byref(data))

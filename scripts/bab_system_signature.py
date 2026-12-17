"""Windows Authenticode trust evidence, not publisher or execution authorization."""
import ctypes as c
from ctypes import wintypes as w
import os
import uuid
import bab_system_powershell as system

class GUID(c.Structure):
    _fields_=[("data",c.c_ubyte*16)]

class FILE_INFO(c.Structure):
    _fields_=[("cbStruct",w.DWORD),("pcwszFilePath",w.LPCWSTR),
              ("hFile",w.HANDLE),("pgKnownSubject",c.c_void_p)]

class TRUST_DATA(c.Structure):
    _fields_=[("cbStruct",w.DWORD),("pPolicyCallbackData",c.c_void_p),
              ("pSIPClientData",c.c_void_p),("dwUIChoice",w.DWORD),
              ("fdwRevocationChecks",w.DWORD),("dwUnionChoice",w.DWORD),
              ("pFile",c.POINTER(FILE_INFO)),("dwStateAction",w.DWORD),
              ("hWVTStateData",w.HANDLE),("pwszURLReference",w.LPCWSTR),
              ("dwProvFlags",w.DWORD),("dwUIContext",w.DWORD),
              ("pSignatureSettings",c.c_void_p)]

def inspect(path):
    if os.name!="nt":
        raise ValueError("native Windows required")
    before=system.inspect(path)
    action=GUID.from_buffer_copy(uuid.UUID("00aac56b-cd44-11d0-8cc2-00c04fc295ee").bytes_le)
    file=FILE_INFO()
    file.cbStruct=c.sizeof(file)
    file.pcwszFilePath=str(path)
    data=TRUST_DATA()
    data.cbStruct=c.sizeof(data)
    data.dwUIChoice=2
    data.fdwRevocationChecks=1
    data.dwUnionChoice=1
    data.pFile=c.pointer(file)
    data.dwStateAction=1
    # Cache-only retrieval; never initiate network access.
    data.dwProvFlags=0x1000|0x80
    verify=c.WinDLL("wintrust",use_last_error=True).WinVerifyTrust
    verify.argtypes=[w.HWND,c.POINTER(GUID),c.POINTER(TRUST_DATA)]
    verify.restype=w.LONG
    try:
        result=verify(w.HWND(-1),c.byref(action),c.byref(data))
        if result!=0:
            raise ValueError("Authenticode trust rejected: 0x%08x"%(result&0xffffffff))
    finally:
        data.dwStateAction=2
        verify(w.HWND(-1),c.byref(action),c.byref(data))
    if system.inspect(path)!=before:
        raise ValueError("system alias evidence changed")
    return {"status":"authenticode-trust-verified",
            "publisher_verified":False,"execution_authorized":False}

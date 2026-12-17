"""Windows Authenticode trust evidence, not publisher or execution authorization."""
import ctypes as c
from ctypes import wintypes as w
import os
import hashlib
import hmac
import re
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

class CERT_CONTEXT(c.Structure):
    _fields_=[("dwCertEncodingType",w.DWORD),("pbCertEncoded",c.POINTER(c.c_ubyte)),
              ("cbCertEncoded",w.DWORD),("pCertInfo",c.c_void_p),("hCertStore",w.HANDLE)]

class PROVIDER_CERT_PREFIX(c.Structure):
    _fields_=[("cbStruct",w.DWORD),("pCert",c.POINTER(CERT_CONTEXT))]

def signer_digest(state):
    dll=c.WinDLL("wintrust",use_last_error=True)
    provider=dll.WTHelperProvDataFromStateData
    provider.argtypes=[w.HANDLE]
    provider.restype=c.c_void_p
    signer=dll.WTHelperGetProvSignerFromChain
    signer.argtypes=[c.c_void_p,w.DWORD,w.BOOL,w.DWORD]
    signer.restype=c.c_void_p
    cert=dll.WTHelperGetProvCertFromChain
    cert.argtypes=[c.c_void_p,w.DWORD]
    cert.restype=c.POINTER(PROVIDER_CERT_PREFIX)
    p=provider(state)
    s=signer(p,0,False,0) if p else None
    leaf=cert(s,0) if s else None
    if not leaf or not leaf.contents.pCert:
        raise ValueError("verified signer certificate unavailable")
    context=leaf.contents.pCert.contents
    if not context.pbCertEncoded or not 0<context.cbCertEncoded<=1048576:
        raise ValueError("invalid signer certificate")
    return hashlib.sha256(c.string_at(context.pbCertEncoded,context.cbCertEncoded)).hexdigest()

def inspect(path, *, approved_signer_sha256=None):
    if approved_signer_sha256 is not None and (
            not isinstance(approved_signer_sha256,str)
            or not re.fullmatch(r"[0-9a-f]{64}",approved_signer_sha256)):
        raise ValueError("invalid approved signer digest")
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
        fingerprint=signer_digest(data.hWVTStateData)
        if approved_signer_sha256 is not None and not hmac.compare_digest(
                fingerprint,approved_signer_sha256):
            raise ValueError("signer certificate differs from approved identity")
    finally:
        data.dwStateAction=2
        verify(w.HWND(-1),c.byref(action),c.byref(data))
    if system.inspect(path)!=before:
        raise ValueError("system alias evidence changed")
    return {"status":"authenticode-trust-verified",
            "signer_sha256":fingerprint,
            "publisher_verified":approved_signer_sha256 is not None,
            "execution_authorized":False}

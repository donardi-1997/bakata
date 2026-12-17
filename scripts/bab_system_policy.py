"""Restricted system shell evidence; not integrated into launch or ACL paths."""
import hashlib
import hmac
import os
import re
import bab_system_powershell as system
import bab_system_signature as signature
import bbr_fs
import bab_system_catalog as catalog

def inspect(path, *, approved_sha256, approved_signer_sha256):
    return _inspect(path, approved_sha256=approved_sha256,
                    approved_signer_sha256=approved_signer_sha256,
                    verify_signer=signature.inspect)

def _inspect(path, *, approved_sha256, approved_signer_sha256, verify_signer):
    for value in (approved_sha256,approved_signer_sha256):
        if not isinstance(value,str) or not re.fullmatch(r"[0-9a-f]{64}",value):
            raise ValueError("independently approved digest required")
    path=bbr_fs.check_path(path)
    aliases=system.inspect(path)
    before=path.lstat()
    def fingerprint():
        h=hashlib.sha256()
        with path.open("rb") as stream:
            opened=os.fstat(stream.fileno())
            if not os.path.samestat(before,opened):
                raise ValueError("system binary replaced")
            for chunk in iter(lambda:stream.read(1048576),b""):
                h.update(chunk)
            end=os.fstat(stream.fileno())
        current=bbr_fs.check_path(path).lstat()
        for info in (opened,end,current):
            if (not os.path.samestat(before,info)
                    or (info.st_size,info.st_mtime_ns,info.st_nlink)!=
                       (before.st_size,before.st_mtime_ns,before.st_nlink)):
                raise ValueError("system binary changed")
        digest=h.hexdigest()
        if not hmac.compare_digest(digest,approved_sha256):
            raise ValueError("system binary digest mismatch")
        return digest
    fingerprint()
    signed=verify_signer(path,approved_signer_sha256=approved_signer_sha256)
    if (signed["status"]!="authenticode-trust-verified"
            or signed["publisher_verified"] is not True
            or signed["signer_sha256"]!=approved_signer_sha256
            or signed["execution_authorized"] is not False):
        raise ValueError("system signer evidence mismatch")
    fingerprint()
    if system.inspect(path)!=aliases:
        raise ValueError("system aliases changed")
    return {"status":"system-policy-evidence-verified",
            "sha256":approved_sha256,"signer_sha256":approved_signer_sha256,
            "aliases":aliases["aliases"],"execution_authorized":False}


def inspect_catalog(path, *, approved_sha256, approved_signer_sha256):
    """Use verified catalog membership instead of embedded signature evidence."""
    return _inspect(path, approved_sha256=approved_sha256,
                    approved_signer_sha256=approved_signer_sha256,
                    verify_signer=_catalog_signer)

def _catalog_signer(path, *, approved_signer_sha256):
    evidence=catalog.inspect(path,verify_signature=True)
    if (evidence["signature_verified"] is not True
            or evidence["execution_authorized"] is not False
            or not hmac.compare_digest(evidence["signer_sha256"],approved_signer_sha256)):
        raise ValueError("catalog signer evidence mismatch")
    return {"status":"authenticode-trust-verified",
            "publisher_verified":True,"signer_sha256":evidence["signer_sha256"],
            "execution_authorized":False}


def inspect_system(path, *, approved_sha256, approved_signer_sha256):
    """Combine catalog and native ACL evidence, without launch authority."""
    import bab_system_acl as acl
    def check_acl():
        result=acl.inspect(path)
        if (result.get("status")!="system-alias-acl-verified"
                or type(result.get("checked")) is not int
                or result["checked"]<2
                or result.get("execution_authorized") is not False):
            raise ValueError("system ACL evidence rejected")
        return result
    before=check_acl()
    evidence=inspect_catalog(path,approved_sha256=approved_sha256,
                             approved_signer_sha256=approved_signer_sha256)
    if check_acl()!=before:
        raise ValueError("system ACL evidence changed")
    if system.inspect(path)["aliases"]!=evidence["aliases"]:
        raise ValueError("system aliases changed after ACL inspection")
    return {**evidence,"status":"system-shell-preflight-verified",
            "acl_paths_checked":before["checked"],"execution_authorized":False}

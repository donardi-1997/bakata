"""Host-only candidate reader identity probe; no CLI, secret or provider call.

The future approved controller must own activation and independent lifecycle
admission. This module does not enable Roles Anywhere or refresh credentials.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

ACCOUNT="765761474007"
REGION="us-east-1"
ROLE="BakataIntelligenceDropiCatalogReader"
ROLE_ARN=f"arn:aws:iam::{ACCOUNT}:role/{ROLE}"
ANCHOR=f"arn:aws:rolesanywhere:{REGION}:{ACCOUNT}:trust-anchor/bab496f6-d084-4b2b-903a-4766c7f692f2"
PROFILE=f"arn:aws:rolesanywhere:{REGION}:{ACCOUNT}:profile/e4832a27-3259-44e5-a53d-92bd746fa470"
HELPER=Path("/opt/bakata/credential-broker/aws_signing_helper")
HELPER_SHA="3553fdc515e5682541a9ebdd37031ec7f461169aa13ccbb6fbd5b7259644113d"
PKI=Path("/etc/bakata/research/reader-identity/client")
CA_BUNDLE="/etc/ssl/certs/ca-certificates.crt"
ENV={"PATH":"/usr/bin:/bin","HOME":"/nonexistent","LC_ALL":"C",
     "AWS_EC2_METADATA_DISABLED":"true","AWS_CONFIG_FILE":"/dev/null",
     "AWS_SHARED_CREDENTIALS_FILE":"/dev/null"}


def _trusted(path,mode,*,directory=False):
    s=path.lstat()
    kind=stat.S_ISDIR if directory else stat.S_ISREG
    if (path.resolve()!=path or not kind(s.st_mode) or s.st_uid!=0 or s.st_gid!=0
            or stat.S_IMODE(s.st_mode)!=mode or (not directory and s.st_nlink!=1)):
        raise ValueError("Untrusted reader file")


def verify_local():
    if os.geteuid()!=0:
        raise ValueError("Host-only root reader required")
    for path in (PKI.parent,PKI):
        _trusted(path,0o700,directory=True)
    for name in ("client.pem","client.key"):
        _trusted(PKI/name,0o400)
    _trusted(HELPER,0o755)
    # Verify every ancestor cannot be replaced by an unprivileged account.
    for path in set((*HELPER.parents,*PKI.parents)):
        s=path.lstat()
        if (path.resolve()!=path or not stat.S_ISDIR(s.st_mode) or s.st_uid!=0
                or s.st_mode & 0o022):
            raise ValueError("Untrusted reader ancestor")
    with HELPER.open("rb") as f:
        if hashlib.file_digest(f,"sha256").hexdigest()!=HELPER_SHA:
            raise ValueError("Signing helper checksum mismatch")


def helper_args():
    return [str(HELPER),"credential-process","--certificate",str(PKI/"client.pem"),
            "--private-key",str(PKI/"client.key"),"--region",REGION,
            "--trust-anchor-arn",ANCHOR,"--profile-arn",PROFILE,
            "--role-arn",ROLE_ARN,"--session-duration","900"]


def _unique(pairs):
    out={}
    for k,v in pairs:
        if k in out:raise ValueError("Duplicate credential key")
        out[k]=v
    return out


def parse_session(raw,now):
    try:
        if type(raw) is not bytes or not 0<len(raw)<=32768:
            raise ValueError()
        data=json.loads(raw,object_pairs_hook=_unique)
        if (not isinstance(data,dict) or set(data)!={"Version","AccessKeyId","SecretAccessKey","SessionToken","Expiration"}
                or type(data["Version"]) is not int or data["Version"]!=1):
            raise ValueError()
        if not re.fullmatch(r"ASIA[A-Z0-9]{16}",data["AccessKeyId"]):
            raise ValueError()
        for name,maximum in (("SecretAccessKey",128),("SessionToken",16384)):
            if not re.fullmatch(r"[!-~]{1,"+str(maximum)+r"}",data[name]):
                raise ValueError()
        expiry=datetime.fromisoformat(data["Expiration"].replace("Z","+00:00"))
        remaining=(expiry-now).total_seconds()
        if not 60<=remaining<=900:
            raise ValueError()
        return data
    except Exception:
        raise ValueError("Invalid temporary reader session") from None


def validate_identity(identity):
    if (not isinstance(identity,dict) or identity.get("Account")!=ACCOUNT
            or not re.fullmatch(r"arn:aws:sts::"+ACCOUNT+r":assumed-role/"+ROLE+r"/[A-Za-z0-9+=,.@_-]{2,64}",identity.get("Arn",""))):
        raise ValueError("Dedicated reader STS identity required")


def _sts(data):
    # Explicit session keys only; no default credential chain or refresh.
    # The trusted caller must start a clean host process with no SDK debug.
    import botocore.session
    from botocore.config import Config
    session=botocore.session.Session(session_vars={
        "config_file":(None,None,"/dev/null",None),
        "credentials_file":(None,None,"/dev/null",None),
        "profile":(None,None,None,None)})
    return session.create_client("sts",region_name=REGION,
        endpoint_url="https://sts.us-east-1.amazonaws.com",
        verify=CA_BUNDLE,aws_access_key_id=data["AccessKeyId"],
        aws_secret_access_key=data["SecretAccessKey"],aws_session_token=data["SessionToken"],
        config=Config(connect_timeout=3,read_timeout=5,retries={"total_max_attempts":1},
                      proxies={},ignore_configured_endpoint_urls=True))


def probe_identity(*,admit,clock=lambda:datetime.now(timezone.utc)):
    """One bounded helper invocation, then STS only; returns sanitized status.

    admit is an internal integration gate, not an authorization boundary by
    itself. No caller/CLI is installed here. Never log subprocess output.
    """
    try:
        if admit() is not True:
            raise ValueError()
        verify_local()
        result=subprocess.run(helper_args(),env=ENV,stdin=subprocess.DEVNULL,
             stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=20,check=True)
        data=parse_session(result.stdout,clock())
        if admit() is not True:
            raise ValueError()
        client=_sts(data)
        try:
            validate_identity(client.get_caller_identity())
        finally:
            client.close()
        return {"state":"reader-authentication-pass","role":ROLE,"region":REGION,
                "secret_reads":0,"provider_calls":0}
    except Exception:
        raise ValueError("Reader authentication blocked or uncertain; no retry") from None

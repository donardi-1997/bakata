#!/usr/bin/env python3
"""Offline package verification and read-only AWS portal preflight; never provisions."""
import argparse
import base64
import hashlib
import json
import re
import subprocess
import zipfile
from pathlib import Path

from package_bakata_control_portal import FILES
from bpr_provenance import is_main_ancestor

SHA=re.compile(r"[0-9a-f]{40}")
ACCOUNT=re.compile(r"[0-9]{12}")
BUCKET=re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
REGION="us-east-1"
LIMIT=2*1024*1024
EXPECTED={"portal.zip","template.json","source-commit","SHA256SUMS"}

def read_file(path):
    if path.is_symlink() or not path.is_file() or not 0<path.stat().st_size<=LIMIT:
        raise ValueError("invalid-package-file")
    with path.open("rb") as stream:
        raw=stream.read(LIMIT+1)
    if len(raw)>LIMIT:
        raise ValueError("package-too-large")
    return raw

def digest(data):
    return hashlib.sha256(data).hexdigest()

def git_blob(root,sha,path):
    result=subprocess.run(["git","-C",str(root),"show",f"{sha}:{path}"],check=True,
                          capture_output=True,timeout=15)
    if len(result.stdout)>LIMIT:
        raise ValueError("git-blob-too-large")
    return result.stdout

def verify_package(root,folder,source):
    if not SHA.fullmatch(source) or not is_main_ancestor(root,source):
        raise ValueError("source-not-on-fetched-main")
    if folder.is_symlink() or not folder.is_dir() or {p.name for p in folder.iterdir()}!=EXPECTED:
        raise ValueError("unexpected-package-files")
    raw={name:read_file(folder/name) for name in EXPECTED}
    if raw["source-commit"]!=(source+"\n").encode("ascii"):
        raise ValueError("source-commit-mismatch")
    checks=raw["SHA256SUMS"].decode("ascii").splitlines()
    required={"portal.zip","template.json","source-commit"}
    if len(checks)!=3:
        raise ValueError("invalid-checksums")
    names=set()
    for line in checks:
        m=re.fullmatch(r"([0-9a-f]{64})  (portal\.zip|template\.json|source-commit)",line)
        if not m or m[2] in names or digest(raw[m[2]])!=m[1]:
            raise ValueError("checksum-mismatch")
        names.add(m[2])
    if names!=required or raw["template.json"]!=git_blob(root,source,"infra/ops-control/template.json"):
        raise ValueError("template-mismatch")
    import io
    with zipfile.ZipFile(io.BytesIO(raw["portal.zip"])) as archive:
        entries=archive.infolist()
        if len(entries)!=len(FILES) or set(archive.namelist())!=set(FILES):
            raise ValueError("unexpected-zip-entries")
        for entry in entries:
            if entry.file_size>LIMIT or entry.is_dir() or (entry.external_attr>>16)&0o170000!=0o100000:
                raise ValueError("invalid-zip-entry")
            if archive.read(entry)!=git_blob(root,source,FILES[entry.filename]):
                raise ValueError("package-source-mismatch")
    return {"source_commit":source,"package_sha256":digest(raw["portal.zip"]),
            "template_sha256":digest(raw["template.json"]),"package_bytes":len(raw["portal.zip"]),"files":len(FILES)}

def aws_read(profile,*args):
    result=subprocess.run(["aws","--profile",profile,"--region",REGION,"--output","json","--no-cli-pager",*args],
                          check=True,capture_output=True,text=True,timeout=20)
    return json.loads(result.stdout)

def assess_aws(read,account,bucket=None):
    checks={}
    def check(name,fn):
        try:
            checks[name]="verified" if fn() else "blocked"
        except (ValueError,KeyError,TypeError,AttributeError,OSError,subprocess.SubprocessError):
            checks[name]="unknown"
    check("account",lambda:read("sts","get-caller-identity").get("Account")==account)
    if checks["account"]!="verified":
        return checks
    check("lambda-unreserved-capacity",lambda:read("lambda","get-account-settings")["AccountLimit"]["UnreservedConcurrentExecutions"]>=2)
    if not bucket:
        checks["private-versioned-package-bucket"]="pending"
        return checks
    args=("--bucket",bucket,"--expected-bucket-owner",account)
    check("bucket-region",lambda:read("s3api","get-bucket-location",*args).get("LocationConstraint") in (None,"us-east-1"))
    check("bucket-versioning",lambda:read("s3api","get-bucket-versioning",*args).get("Status")=="Enabled")
    def private_block():
        config=read("s3api","get-public-access-block",*args)["PublicAccessBlockConfiguration"]
        return all(config.get(k) is True for k in ("BlockPublicAcls","IgnorePublicAcls","BlockPublicPolicy","RestrictPublicBuckets"))
    check("bucket-public-access-block",private_block)
    check("bucket-not-public",lambda:read("s3api","get-bucket-policy-status",*args)["PolicyStatus"]["IsPublic"] is False)
    check("bucket-owner-enforced",lambda:read("s3api","get-bucket-ownership-controls",*args)["OwnershipControls"]["Rules"]==[{"ObjectOwnership":"BucketOwnerEnforced"}])
    def encrypted():
        rules=read("s3api","get-bucket-encryption",*args)["ServerSideEncryptionConfiguration"]["Rules"]
        return bool(rules) and all(r["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"] in ("AES256","aws:kms","aws:kms:dsse") for r in rules)
    check("bucket-encryption",encrypted)
    return checks

def assess_object(read,checks,account,bucket,evidence,version=None):
    """Bind the exact version, checksum and length to a verified local package."""
    if not version:
        return {"state":"pending"}
    if not bucket or not checks or any(value!="verified" for value in checks.values()):
        return {"state":"blocked"}
    if (not isinstance(version,str) or version=="null" or not version.strip()
            or len(version)>1024 or any(ord(c)<32 or ord(c)==127 for c in version)):
        return {"state":"blocked"}
    key=f"releases/{evidence['source_commit']}/{evidence['package_sha256']}/portal.zip"
    expected=base64.b64encode(bytes.fromhex(evidence["package_sha256"])).decode("ascii")
    try:
        head=read("s3api","head-object","--bucket",bucket,"--key",key,
                  "--version-id",version,"--checksum-mode","ENABLED","--expected-bucket-owner",account)
        if (head.get("VersionId")!=version or head.get("DeleteMarker") is True
                or head.get("ChecksumSHA256")!=expected or head.get("ContentLength")!=evidence["package_bytes"]
                or head.get("ServerSideEncryption") not in ("AES256","aws:kms","aws:kms:dsse")
                or head.get("ChecksumType") not in (None,"FULL_OBJECT")):
            return {"state":"blocked"}
        return {"state":"verified","key":key,"version":version,"sha256":evidence["package_sha256"]}
    except (ValueError,KeyError,TypeError,AttributeError,OSError,subprocess.SubprocessError):
        return {"state":"unknown"}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source",required=True)
    p.add_argument("--package",type=Path,required=True)
    p.add_argument("--repo",type=Path,default=Path(__file__).resolve().parents[1])
    p.add_argument("--profile",default="bakata")
    p.add_argument("--account",required=True)
    p.add_argument("--bucket")
    p.add_argument("--version",help="Explicit S3 object version, never latest")
    args=p.parse_args()
    if not SHA.fullmatch(args.source) or not ACCOUNT.fullmatch(args.account) or (args.bucket and not BUCKET.fullmatch(args.bucket)):
        p.error("invalid identity")
    try:
        evidence=verify_package(args.repo,args.package,args.source)
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError,zipfile.BadZipFile):
        print(json.dumps({"decision":"NO-GO","package":"rejected","provisioned":False}))
        return 2
    read=lambda *cmd:aws_read(args.profile,*cmd)
    checks=assess_aws(read,args.account,args.bucket)
    obj=assess_object(read,checks,args.account,args.bucket,evidence,args.version)
    pending=["exact-head-foundation-and-portal-run-review","approved-budget","reviewed-cloudformation-change-set","authorized-user-and-live-mfa-acceptance"]
    if obj["state"]!="verified":
        pending.append("versioned-s3-object-integrity")
    print(json.dumps({"schema":"bakata-control-portal-preflight-v2","decision":"NO-GO","package":evidence,
          "aws":checks,"object":obj,"pending":pending,"provisioned":False},indent=2,sort_keys=True))
    return 0 if all(v=="verified" for v in checks.values()) and obj["state"]=="verified" else 2

if __name__=="__main__":
    raise SystemExit(main())

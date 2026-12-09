#!/usr/bin/env python3
"""Operator-local portal package publication, never an infrastructure deployment."""
import argparse
import base64
import hashlib
import io
import json
from pathlib import Path
import stat
import subprocess
import tempfile
import zipfile

from bakata_control_portal_preflight import (
    ACCOUNT, SHA, BUCKET, LIMIT, EXPECTED, verify_package, assess_aws, assess_object, aws_read,
)
from bpr_provenance import REPOSITORY, GitHubApi, validate_ci_run, ProvenanceError, is_main_ancestor

WORKFLOW=".github/workflows/ops-portal-validation.yml"
ACCOUNT_ID="765761474007"
STACK="bakata-control-storage"

def positive(value):
    return type(value) is int and value>0

def source_artifact(api, source):
    if not SHA.fullmatch(source):
        raise ValueError("invalid-source")
    runs=api.pages(f"actions/runs?head_sha={source}","workflow_runs")
    ci=validate_ci_run(runs,lambda rid,attempt:api.pages(f"actions/runs/{rid}/attempts/{attempt}/jobs","jobs"),
                       source,fetch_source=api.json)
    candidates=[r for r in runs if r.get("path","").split("@",1)[0]==WORKFLOW and
                r.get("head_sha")==source and r.get("head_branch")=="main" and r.get("event")=="push"]
    if not candidates or any(not all(positive(r.get(k)) for k in ("id","run_number","run_attempt")) for r in candidates):
        raise ValueError("portal-run-missing")
    run=max(candidates,key=lambda r:(r["run_number"],r["run_attempt"]))
    if run.get("repository",{}).get("full_name")!=REPOSITORY or run.get("status")!="completed" or run.get("conclusion")!="success":
        raise ValueError("portal-run-not-successful")
    rid,attempt=run["id"],run["run_attempt"]
    jobs=api.pages(f"actions/runs/{rid}/attempts/{attempt}/jobs","jobs")
    for required in ("offline","browser","package"):
        matches=[j for j in jobs if j.get("name")==required]
        if len(matches)!=1 or matches[0].get("status")!="completed" or matches[0].get("conclusion")!="success":
            raise ValueError("portal-job-not-successful")
    name=f"bakata-control-portal-{source}-{rid}-{attempt}"
    artifacts=api.pages(f"actions/runs/{rid}/artifacts","artifacts")
    matches=[a for a in artifacts if a.get("name")==name]
    if len(matches)!=1:
        raise ValueError("artifact-not-unique")
    a=matches[0]
    digest=a.get("digest")
    if not positive(a.get("id")) or a.get("expired") is not False or not positive(a.get("size_in_bytes")) or a["size_in_bytes"]>LIMIT or not isinstance(digest,str) or not digest.startswith("sha256:") or len(digest)!=71:
        raise ValueError("artifact-invalid")
    return {"artifact_id":a["id"],"artifact_digest":digest,"run_id":rid,"attempt":attempt,"foundation":ci}

def unpack(raw, expected_digest, folder):
    if not 0<len(raw)<=LIMIT or "sha256:"+hashlib.sha256(raw).hexdigest()!=expected_digest:
        raise ValueError("outer-artifact-digest-mismatch")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        rows=z.infolist()
        if len(rows)!=len(EXPECTED) or set(z.namelist())!=EXPECTED:
            raise ValueError("unexpected-outer-entries")
        if sum(row.file_size for row in rows)>LIMIT:
            raise ValueError("outer-entries-too-large")
        for row in rows:
            kind=(row.external_attr>>16)&0o170000
            if row.is_dir() or kind not in (0,stat.S_IFREG) or row.file_size<=0:
                raise ValueError("outer-entry-invalid")
            with (folder/row.filename).open("xb") as out:
                out.write(z.read(row))

def storage_bucket(read,account):
    if account!=ACCOUNT_ID or read("sts","get-caller-identity").get("Account")!=account:
        raise ValueError("wrong-account")
    stacks=read("cloudformation","describe-stacks","--stack-name",STACK)["Stacks"]
    if len(stacks)!=1:
        raise ValueError("storage-stack-ambiguous")
    s=stacks[0]
    if s.get("StackName")!=STACK or s.get("StackStatus") not in ("CREATE_COMPLETE","UPDATE_COMPLETE") or {t["Key"]:t["Value"] for t in s.get("Tags",[])}.get("Project")!="bakata-control":
        raise ValueError("storage-stack-not-ready")
    outputs=[x["OutputValue"] for x in s.get("Outputs",[]) if x.get("OutputKey")=="BucketName"]
    if len(outputs)!=1 or not BUCKET.fullmatch(outputs[0]):
        raise ValueError("storage-bucket-ambiguous")
    return outputs[0]

def publish(read,account,bucket,checks,evidence,folder,enabled=False):
    if not checks or any(v!="verified" for v in checks.values()):
        raise ValueError("storage-preflight-blocked")
    key=f"releases/{evidence['source_commit']}/{evidence['package_sha256']}/portal.zip"
    args=("--bucket",bucket,"--expected-bucket-owner",account)
    history=read("s3api","list-object-versions",*args,"--prefix",key)
    if history.get("IsTruncated") or history.get("NextToken"):
        raise ValueError("object-history-incomplete")
    versions=[v for v in history.get("Versions",[]) if v.get("Key")==key]
    deletes=[v for v in history.get("DeleteMarkers",[]) if v.get("Key")==key]
    if deletes or len(versions)>1:
        raise ValueError("object-history-needs-reconciliation")
    if versions:
        version=versions[0].get("VersionId")
        result=assess_object(read,checks,account,bucket,evidence,version)
        if result["state"]!="verified":
            raise ValueError("existing-object-unverified")
        return dict(result,publication="already-present")
    if not enabled:
        return {"state":"pending","publication":"not-requested","key":key}
    checksum=base64.b64encode(bytes.fromhex(evidence["package_sha256"])).decode("ascii")
    # AWS CLI takes a filesystem path for streaming binary Body, not JSON/base64.
    response=read("s3api","put-object",*args,"--key",key,"--body",str(folder/"portal.zip"),
                  "--content-type","application/zip","--server-side-encryption","AES256",
                  "--checksum-algorithm","SHA256","--checksum-sha256",checksum,"--if-none-match","*")
    result=assess_object(read,checks,account,bucket,evidence,response.get("VersionId"))
    if result["state"]!="verified":
        raise ValueError("published-object-needs-reconciliation")
    return dict(result,publication="uploaded")

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source",required=True)
    parser.add_argument("--profile",default="bakata")
    parser.add_argument("--repo",type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument("--publish",action="store_true",help="Publish only verified package to existing private storage")
    args=parser.parse_args()
    try:
        if not SHA.fullmatch(args.source) or not is_main_ancestor(args.repo,args.source):
            raise ValueError("source-not-on-fetched-main")
        token=subprocess.run(["gh","auth","token","--hostname","github.com"],check=True,
                             capture_output=True,text=True,timeout=15).stdout.strip()
        api=GitHubApi(REPOSITORY,token,"https://api.github.com")
        artifact=source_artifact(api,args.source)
        with tempfile.TemporaryDirectory(prefix="bco-portal-") as tmp:
            folder=Path(tmp)
            raw=api.download(f"actions/artifacts/{artifact['artifact_id']}/zip")
            unpack(raw,artifact["artifact_digest"],folder)
            evidence=verify_package(args.repo,folder,args.source)
            read=lambda *cmd:aws_read(args.profile,*cmd)
            bucket=storage_bucket(read,ACCOUNT_ID)
            checks=assess_aws(read,ACCOUNT_ID,bucket)
            obj=publish(read,ACCOUNT_ID,bucket,checks,evidence,folder,args.publish)
            print(json.dumps({"decision":"NO-GO","artifact":artifact,"package":evidence,"bucket":bucket,
                              "object":obj,"portal_provisioned":False},indent=2,sort_keys=True))
            return 0
    except (ValueError,KeyError,TypeError,AttributeError,OSError,RuntimeError,subprocess.SubprocessError,zipfile.BadZipFile):
        print(json.dumps({"decision":"NO-GO","publication":"blocked-or-reconciliation-required","portal_provisioned":False}))
        return 2

if __name__=="__main__":
    raise SystemExit(main())

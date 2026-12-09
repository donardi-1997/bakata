#!/usr/bin/env python3
"""Operator-local P0 collector. No credentials or raw command output enter the portal."""
import argparse
import base64
import datetime as dt
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from bakata_ops_targets import destination  # noqa: E402  single reviewed inventory

ACCOUNT="765761474007"
REGION="us-east-1"
REPO="donardi-1997/bakata"
PRODUCTION=destination("production")
NODE=PRODUCTION.managed_instance
HOST=PRODUCTION.hostname
BUCKET="bakata-control-storage-packagebucket-e2v3ayi3y7c3"
KEY="observability/p0/current.json"
WORKFLOWS={"foundation":431132324,"portal":443480569,"preflight":443563102}
HOST_COMMAND=r'''set -eu
test "$(hostname -s)" = @HOST@
repo=/home/ubuntu/bakata
wp=bakata-wordpress-1
db=bakata-db-1
test -f /run/lock/bakata-deploy.lock
test ! -L /run/lock/bakata-deploy.lock
test "$(stat -c %u /run/lock/bakata-deploy.lock)" = 0
exec 9</run/lock/bakata-deploy.lock
flock -s -n 9
printf 'commit=%s\n' "$(runuser -u ubuntu -- git -C "$repo" rev-parse HEAD)"
if runuser -u ubuntu -- git -C "$repo" diff --quiet && runuser -u ubuntu -- git -C "$repo" diff --cached --quiet; then echo tracked=clean; else echo tracked=dirty_or_unknown; fi
printf 'wp=%s\n' "$(docker inspect --format '{{.State.Health.Status}}' "$wp" 2>/dev/null || true)"
printf 'db=%s\n' "$(docker inspect --format '{{.State.Health.Status}}' "$db" 2>/dev/null || true)"
if [ "$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/www/html/wp-content/plugins/bakata-core"}}{{.Source}}:{{.RW}}{{end}}{{end}}' "$wp")" = "$repo/wp-content/plugins/bakata-core:false" ] && [ "$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/www/html/wp-content/themes/bakata"}}{{.Source}}:{{.RW}}{{end}}{{end}}' "$wp")" = "$repo/wp-content/themes/bakata:false" ]; then echo mounts=verified; else echo mounts=unknown; fi
if [ ! -e /var/lib/bakata-production-release/in-progress ] && [ ! -L /var/lib/bakata-production-release/in-progress ]; then echo release_marker=clear; else echo release_marker=present; fi
'''.replace("@HOST@", HOST)

def run_json(*args):
    return json.loads(subprocess.run(args,check=True,capture_output=True,timeout=35).stdout)

def aws(profile,*args):
    return run_json("aws","--profile",profile,"--region",REGION,"--output","json","--no-cli-pager",*args)

def parse_host(raw):
    keys={"commit","tracked","wp","db","mounts","release_marker"}
    rows={}
    for line in raw.splitlines():
        k,sep,v=line.partition("=")
        if not sep or k not in keys or k in rows:
            raise ValueError("invalid-host-evidence")
        rows[k]=v
    if set(rows)!=keys:
        raise ValueError("invalid-host-evidence")
    commit=rows["commit"]
    if commit!="unknown" and not re.fullmatch(r"[a-f0-9]{40}",commit):
        raise ValueError("invalid-host-evidence")
    return {"commit":commit if commit!="unknown" else None,"tracked":"clean" if rows["tracked"]=="clean" else "unknown",
            "mounts":"verified" if rows["mounts"]=="verified" else "unknown",
            "release_marker":"clear" if rows["release_marker"]=="clear" else "unknown",
            "wordpress":rows["wp"] if rows["wp"] in ("healthy","unhealthy") else "unknown",
            "database":rows["db"] if rows["db"] in ("healthy","unhealthy") else "unknown"}

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def probe(url,woo=False):
    # Only fixed production HTTPS URLs; no authentication, writes, or redirects.
    if url not in ("https://bakata.store/","https://bakata.store/wp-json/wc/store/v1/products?per_page=1"):
        raise ValueError("invalid-probe-url")
    try:
        opener=urllib.request.build_opener(NoRedirect())
        with opener.open(urllib.request.Request(url,headers={"User-Agent":"Bakata-Control-P0/1","Accept":"application/json" if woo else "text/html"}),timeout=5) as r:
            if r.status!=200:
                return "unhealthy"
            if woo:
                data=r.read(524289)
                if len(data)>524288 or not isinstance(json.loads(data),list):
                    return "unknown"
            return "healthy"
    except urllib.error.HTTPError:
        return "unhealthy"
    except Exception:
        return "unknown"

def collect_host(profile):
    nodes=aws(profile,"ssm","describe-instance-information","--filters","Key=InstanceIds,Values="+NODE)["InstanceInformationList"]
    if len(nodes)!=1 or nodes[0].get("ComputerName")!=HOST+".ec2.internal" or nodes[0].get("PingStatus")!="Online":
        raise ValueError("host-not-verified")
    response=aws(profile,"ssm","send-command","--instance-ids",NODE,"--document-name","AWS-RunShellScript",
                 "--parameters",json.dumps({"commands":[HOST_COMMAND],"executionTimeout":["30"]}),
                 "--timeout-seconds","60","--comment","Bakata Control P0 read-only host evidence")
    cid=response["Command"]["CommandId"]
    for _ in range(15):
        try:
            row=aws(profile,"ssm","get-command-invocation","--command-id",cid,"--instance-id",NODE)
        except subprocess.CalledProcessError:
            time.sleep(2)
            continue
        if row.get("Status")=="Success" and row.get("ResponseCode")==0:
            return parse_host(row["StandardOutputContent"])
        if row.get("Status") not in ("Pending","InProgress","Delayed"):
            break
        time.sleep(2)
    raise ValueError("host-observation-unavailable")

def collect_ci():
    result=[]
    for name,wid in WORKFLOWS.items():
        try:
            runs=run_json("gh","api",f"repos/{REPO}/actions/workflows/{wid}/runs?branch=main&per_page=1")["workflow_runs"]
            if not runs:
                continue
            row=runs[0]
            if row.get("head_branch")!="main" or row.get("head_repository",{}).get("full_name")!=REPO or row.get("repository",{}).get("full_name")!=REPO or row.get("workflow_id")!=wid:
                continue
            result.append({"workflow":name,"run_id":row["id"],"head_sha":row["head_sha"],"status":row["status"],"conclusion":row["conclusion"]})
        except (ValueError,KeyError,TypeError,OSError,subprocess.SubprocessError):
            continue
    return result

def publish(profile,evidence,*,key=KEY):
    if key not in (KEY,"observability/p1/current.json","observability/p2/current.json"):
        raise ValueError("invalid-evidence-key")
    args=("--bucket",BUCKET,"--expected-bucket-owner",ACCOUNT)
    if aws(profile,"s3api","get-bucket-versioning",*args).get("Status")!="Enabled":
        raise ValueError("bucket-not-versioned")
    block=aws(profile,"s3api","get-public-access-block",*args)["PublicAccessBlockConfiguration"]
    if not all(block.get(k) is True for k in ("BlockPublicAcls","IgnorePublicAcls","BlockPublicPolicy","RestrictPublicBuckets")):
        raise ValueError("bucket-not-private")
    listing=aws(profile,"s3api","list-objects-v2",*args,"--prefix",key)
    if listing.get("IsTruncated"):
        raise ValueError("object-history-incomplete")
    current=[x for x in listing.get("Contents",[]) if x["Key"]==key]
    if len(current)>1:
        raise ValueError("object-ambiguous")
    conditional=("--if-match",current[0]["ETag"]) if current else ("--if-none-match","*")
    raw=json.dumps(evidence,sort_keys=True,separators=(",",":")).encode()
    if len(raw)>16384:
        raise ValueError("evidence-too-large")
    checksum=base64.b64encode(hashlib.sha256(raw).digest()).decode()
    with tempfile.TemporaryDirectory(prefix="bakata-p0-") as folder:
        path=Path(folder)/"p0.json"
        path.write_bytes(raw)
        put=aws(profile,"s3api","put-object",*args,"--key",key,"--body",str(path),"--content-type","application/json",
                "--server-side-encryption","AES256","--checksum-algorithm","SHA256","--checksum-sha256",checksum,*conditional)
        version=put["VersionId"]
        if not version or version=="null":
            raise ValueError("missing-version")
        head=aws(profile,"s3api","head-object",*args,"--key",key,"--version-id",version,"--checksum-mode","ENABLED")
        if head.get("VersionId")!=version or head.get("ChecksumSHA256")!=checksum or head.get("ContentLength")!=len(raw):
            raise ValueError("publication-needs-reconciliation")
    return version

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile",default="bakata")
    p.add_argument("--publish",action="store_true")
    args=p.parse_args()
    try:
        if aws(args.profile,"sts","get-caller-identity").get("Account")!=ACCOUNT:
            raise ValueError("wrong-account")
        captured=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        try:
            host=collect_host(args.profile)
        except (ValueError,KeyError,TypeError,OSError,subprocess.SubprocessError):
            host={}
        host["storefront"]=probe("https://bakata.store/")
        host["woo_store_api"]=probe("https://bakata.store/wp-json/wc/store/v1/products?per_page=1",True)
        evidence={"schema":"bakata-control-p0-v1","captured":captured,"production":host,"workflows":collect_ci()}
        version=publish(args.profile,evidence) if args.publish else None
        print(json.dumps({"evidence":evidence,"published_version":version},indent=2))
        return 0
    except (ValueError,KeyError,TypeError,OSError,subprocess.SubprocessError):
        print(json.dumps({"state":"blocked-or-reconciliation-required"}))
        return 2

if __name__=="__main__":
    raise SystemExit(main())

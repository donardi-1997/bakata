#!/usr/bin/env python3
"""Read-only P1 collector. Does not deploy, restore, create or delete backups."""
import argparse
import datetime as dt
import decimal
import json
import re
import subprocess
from pathlib import Path
import sys

from collect_p0 import ACCOUNT, aws, publish
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"scripts"))
from bpr_release_gate import validate

KEY="observability/p1/current.json"
# Off-host copies of the 4GB production backup. Reported as a source so the
# portal can show their age; the host-local schedule is owned by A3.
BACKUP="bakata-dev-backups-765761474007-us-east-1"
PREFIX="prod4gb/"
SOURCE={"bucket":BACKUP,"prefix":PREFIX}
FILES={"database.sql.gz","wordpress.tar.gz","receipt.json"}
CHECKSUMS=("SHA256SUMS","MANIFEST.sha256")
SERVICES={"Amazon Lightsail":"lightsail","Amazon Route 53":"route53","AWS Systems Manager":"ssm",
          "Amazon Bedrock":"bedrock","AWS Secrets Manager":"secrets","AWS Cost Explorer":"cost_explorer",
          "Amazon Simple Storage Service":"s3","AWS Lambda":"lambda"}

def backup(profile):
    args=("--bucket",BACKUP,"--expected-bucket-owner",ACCOUNT)
    row=aws(profile,"s3api","list-objects-v2",*args,"--prefix",PREFIX,"--delimiter","/","--max-items","500")
    if row.get("IsTruncated") or row.get("NextToken"):
        raise ValueError("incomplete-backup-list")
    prefixes=[]
    for x in row.get("CommonPrefixes",[]):
        key=x["Prefix"]
        if re.fullmatch(re.escape(PREFIX)+r"backup-[0-9]{8}T[0-9]{6}Z/",key):
            prefixes.append(key)
    if not prefixes:
        return {"state":"unknown","count":0,"source":SOURCE}
    latest=max(prefixes)
    stamp=dt.datetime.strptime(latest,PREFIX+"backup-%Y%m%dT%H%M%SZ/").replace(tzinfo=dt.timezone.utc)
    objects=aws(profile,"s3api","list-objects-v2",*args,"--prefix",latest,"--max-items","100")
    if objects.get("IsTruncated") or objects.get("NextToken"):
        raise ValueError("incomplete-backup-objects")
    sizes={x["Key"][len(latest):]:x["Size"] for x in objects.get("Contents",[]) if x["Key"].startswith(latest)}
    checksum=next((name for name in CHECKSUMS if sizes.get(name,0)>0),None)
    complete=set(FILES).issubset(sizes) and checksum is not None and all(sizes[name]>0 for name in FILES)
    expected=len(FILES)+1
    return {"state":"inventory-complete" if complete else "incomplete","count":len(prefixes),
            "latest":stamp.isoformat(),"files":len(FILES.intersection(sizes))+(1 if checksum else 0),
            "expected":expected,"bytes":sum(sizes.values()),
            "integrity":"not-verified","restore":"not-verified","source":SOURCE}

def costs(profile, today):
    start=today.replace(day=1)
    if start==today:
        return None
    row=aws(profile,"ce","get-cost-and-usage","--time-period",f"Start={start},End={today}",
            "--granularity","MONTHLY","--metrics","UnblendedCost","--group-by","Type=DIMENSION,Key=SERVICE")
    rows=row["ResultsByTime"]
    if row.get("NextPageToken") or len(rows)!=1 or rows[0]["TimePeriod"]!={"Start":str(start),"End":str(today)}:
        raise ValueError("incomplete-cost-results")
    by={}
    for group in rows[0]["Groups"]:
        m=group["Metrics"]["UnblendedCost"]
        value=decimal.Decimal(m["Amount"])
        if not value.is_finite() or m["Unit"]!="USD":
            raise ValueError("invalid-cost")
        label=SERVICES.get(group["Keys"][0],"other")
        by[label]=by.get(label,decimal.Decimal(0))+value
    def micros(value): return int((value*1000000).quantize(decimal.Decimal(1)))
    values=[{"service":k,"usd_micros":micros(v)} for k,v in sorted(by.items())]
    return {"start":str(start),"end_exclusive":str(today),"estimated":bool(rows[0]["Estimated"]),
            "scope":"account","metric":"UnblendedCost","usd_micros":sum(x["usd_micros"] for x in values),"services":values}

def gate(path):
    if path is None:
        return {"decision":"blocked","reason":"no-promotion-manifest"}
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size>1048576:
            raise ValueError("invalid-file")
        result=validate(json.loads(path.read_text(encoding="utf-8")))
        # A structural gate is not provenance verification or execution approval.
        return {"decision":"review-required" if result["decision"]=="eligible-for-human-release-decision" else "blocked",
                "commit":result["commit"],"reason":"manifest-only","manifest_sha256":result["manifest_sha256"]}
    except (ValueError,KeyError,TypeError,OSError,RecursionError):
        return {"decision":"blocked","reason":"invalid-promotion-manifest"}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile",default="bakata")
    parser.add_argument("--publish",action="store_true")
    parser.add_argument("--manifest",type=Path)
    parser.add_argument("--costs",action="store_true",help="Explicit Cost Explorer query; may incur request charges")
    args=parser.parse_args()
    try:
        if aws(args.profile,"sts","get-caller-identity").get("Account")!=ACCOUNT:
            raise ValueError("wrong-account")
        now=dt.datetime.now(dt.timezone.utc)
        evidence={"schema":"bakata-control-p1-v1","captured":now.isoformat(timespec="seconds"),"backup":None,
                  "costs":None,"release":gate(args.manifest)}
        try:
            evidence["backup"]=backup(args.profile)
        except (ValueError,KeyError,TypeError,OSError,subprocess.SubprocessError):
            pass
        if args.costs:
            try:
                evidence["costs"]=costs(args.profile,now.date())
            except (ValueError,KeyError,TypeError,OSError,subprocess.SubprocessError,decimal.InvalidOperation):
                pass
        version=publish(args.profile,evidence,key=KEY) if args.publish else None
        print(json.dumps({"evidence":evidence,"published_version":version},indent=2))
        return 0
    except (ValueError,KeyError,TypeError,OSError,subprocess.SubprocessError):
        print(json.dumps({"state":"blocked-or-reconciliation-required"}))
        return 2
if __name__=="__main__":
    raise SystemExit(main())

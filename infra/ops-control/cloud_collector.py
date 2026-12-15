"""Scheduled evidence producer; no SSM execution or GitHub credentials."""
import base64
import datetime as dt
import decimal
import hashlib
import json
import os
import re
import urllib.request
import urllib.error
import boto3
from botocore.config import Config

ACCOUNT="765761474007"
REGION="us-east-1"
BUCKET="bakata-control-storage-packagebucket-e2v3ayi3y7c3"
BACKUP="bakata-dev-backups-765761474007-us-east-1"
REPO="donardi-1997/bakata"
MACHINE="arn:aws:states:us-east-1:765761474007:stateMachine:bakata-bba-qa"
WORKFLOWS={431132324:"foundation",443480569:"portal",443563102:"preflight"}
ALARMS={"bakata-bba-qa-"+x:y for x,y in (("blocked-agents","blocked-agents"),("runtime-errors","runtime-errors"),("schedule-dropped-invocations","dropped-invocations"),("schedule-target-errors","schedule-target-errors"))}
STATES=("RUNNING","SUCCEEDED","FAILED","TIMED_OUT","ABORTED","PENDING_REDRIVE")
BACKUP_PREFIX="prod4gb/"
FILES={"database.sql.gz","wordpress.tar.gz","receipt.json"}
CHECKSUMS=("SHA256SUMS","MANIFEST.sha256")
SERVICES={"Amazon Lightsail":"lightsail","Amazon Route 53":"route53","AWS Systems Manager":"ssm","Amazon Bedrock":"bedrock","AWS Secrets Manager":"secrets","AWS Cost Explorer":"cost_explorer","Amazon Simple Storage Service":"s3","AWS Lambda":"lambda"}
CONFIG=Config(connect_timeout=3,read_timeout=5,retries={"total_max_attempts":1})

def client(name):
    return boto3.client(name,region_name=REGION,config=CONFIG)

def key(name):
    return "observability/"+name+"/current.json"

def decode_object(r):
    stream=r["Body"]
    try:
        if not 0<r["ContentLength"]<=16384:raise ValueError("size")
        raw=stream.read(16385)
        if len(raw)!=r["ContentLength"] or base64.b64encode(hashlib.sha256(raw).digest()).decode()!=r.get("ChecksumSHA256"):raise ValueError("checksum")
        return json.loads(raw)
    finally: stream.close()

def read(name):
    return decode_object(client("s3").get_object(Bucket=BUCKET,Key=key(name),ExpectedBucketOwner=ACCOUNT,ChecksumMode="ENABLED"))

def write(name,data):
    raw=json.dumps(data,sort_keys=True,separators=(",",":")).encode()
    if not 0<len(raw)<=16384:raise ValueError("size")
    captured=dt.datetime.fromisoformat(data["captured"])
    if captured.tzinfo is None:raise ValueError("timestamp")
    s=client("s3")
    k=key(name)
    args={"Bucket":BUCKET,"ExpectedBucketOwner":ACCOUNT}
    listing=s.list_objects_v2(**args,Prefix=k,MaxKeys=2)
    if listing.get("IsTruncated"):raise ValueError("prefix")
    current=[x for x in listing.get("Contents",[]) if x["Key"]==k]
    if len(current)>1:raise ValueError("object")
    if current:
        etag=current[0]["ETag"]
        previous=s.get_object(**args,Key=k,IfMatch=etag,ChecksumMode="ENABLED")
        version=previous.get("VersionId")
        old=decode_object(previous)
        stamp=dt.datetime.fromisoformat(old["captured"])
        if stamp.tzinfo is None or old.get("schema")!=data["schema"]:raise ValueError("existing")
        if stamp>=captured:
            if not version or version=="null":raise ValueError("version")
            return version
        conditional={"IfMatch":etag}
    else:
        conditional={"IfNoneMatch":"*"}
    checksum=base64.b64encode(hashlib.sha256(raw).digest()).decode()
    r=s.put_object(**args,Key=k,Body=raw,ContentType="application/json",ServerSideEncryption="AES256",ChecksumAlgorithm="SHA256",ChecksumSHA256=checksum,**conditional)
    if not r.get("VersionId") or r["VersionId"]=="null" or r.get("ChecksumSHA256")!=checksum:raise ValueError("write")
    return r["VersionId"]

def optional(fn,default=None):
    try: return fn()
    except Exception: return default

def fresh_host(now):
    x=read("host")
    stamp=dt.datetime.fromisoformat(x["captured"])
    age=(now-stamp).total_seconds()
    if x["schema"]!="bakata-control-host-v1" or stamp.tzinfo is None or not -30<=age<=180: raise ValueError("stale")
    h=x["production"]
    out={k:h[k] for k in ("wordpress","database") if h.get(k) in ("healthy","unhealthy","unknown")}
    out["observed_at"]=out["host_captured"]=stamp.isoformat()
    if (re.fullmatch("[a-f0-9]{40}",h.get("commit","")) and h.get("mounts")=="verified"
            and h.get("release_marker")=="clear"
            and h.get("pointer")=="verified"):
        out.update(commit=h["commit"],tracked="clean" if h.get("tracked")=="clean" else "unknown",
                   pointer="verified",mounts="verified",release_marker="clear")
    out["release_marker"]=h.get("release_marker") if h.get("release_marker") in ("clear","present") else "unknown"
    if type(h.get("resources")) is dict: out["resources"]=h["resources"]
    if out.get("commit") and type(h.get("catalog")) is dict: out["catalog"]=h["catalog"]
    hostname=h.get("hostname")
    if isinstance(hostname,str) and re.fullmatch(r"ip-[0-9]{1,3}-[0-9]{1,3}-[0-9]{1,3}-[0-9]{1,3}",hostname): out["hostname"]=hostname
    node=h.get("node_id") or h.get("managed_node")
    if isinstance(node,str) and re.fullmatch(r"mi-[0-9a-f]{17}",node): out["node_id"]=node
    if type(h.get("containers")) is dict:
        out["containers"]={}
        for role in ("wordpress","mariadb","proxy"):
            row=h["containers"].get(role)
            name=row.get("name") if type(row) is dict else None
            out["containers"][role]={"name":name if name!="unknown" and isinstance(name,str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}",name) else None,
                "status":row.get("status") if type(row) is dict and row.get("status") in ("running","paused","restarting","exited","dead","created") else "unknown"}
    return out

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

def get(url,limit,accept):
    req=urllib.request.Request(url,headers={"User-Agent":"Bakata-Control/2","Accept":accept})
    with urllib.request.build_opener(NoRedirect()).open(req,timeout=5) as r:
        if r.status!=200: raise ValueError("http")
        raw=r.read(limit+1)
        if len(raw)>limit: raise ValueError("size")
        return raw

def probe(woo=False):
    # 2xx healthy (Woo: JSON list too); definitive 4xx/5xx unhealthy;
    # redirects/timeouts/DNS/TLS/malformed bodies unknown.
    try:
        url="https://bakata.store/"+("wp-json/wc/store/v1/products?per_page=1" if woo else "")
        req=urllib.request.Request(url,headers={"User-Agent":"Bakata-Control/2"})
        with urllib.request.build_opener(NoRedirect()).open(req,timeout=5) as r:
            if 300<=r.status<400: return "unknown"
            if not 200<=r.status<300: return "unhealthy"
            if woo:
                raw=r.read(524289)
                if len(raw)>524288 or not isinstance(json.loads(raw),list): return "unknown"
        return "healthy"
    except urllib.error.HTTPError as exc:
        return "unknown" if 300<=exc.code<400 else "unhealthy" if 400<=exc.code<600 else "unknown"
    except Exception: return "unknown"

def ci():
    rows=json.loads(get("https://api.github.com/repos/"+REPO+"/actions/runs?branch=main&per_page=50",1048576,"application/vnd.github+json"))["workflow_runs"]
    found={}
    for r in rows[:50]:
        wid=r.get("workflow_id")
        if wid not in WORKFLOWS or r.get("head_branch")!="main" or r.get("head_repository",{}).get("full_name")!=REPO or r.get("repository",{}).get("full_name")!=REPO: continue
        item={"workflow":WORKFLOWS[wid],"run_id":r["id"],"head_sha":r["head_sha"],"status":r["status"],"conclusion":r["conclusion"]}
        for k in ("created_at","run_started_at","updated_at","event","run_attempt"):
            if k in r: item[k]=r[k]
        if wid not in found: found[wid]=dict(item,history=[])
        history=found[wid]["history"]
        if len(history)<5 and not any(x["run_id"]==item["run_id"] for x in history): history.append(item)
    return list(found.values())

def repository_activity(now):
    # Fixed public repository; no credentials, pagination or arbitrary URLs.
    root="https://api.github.com/repos/"+REPO
    accept="application/vnd.github+json"
    def pull_requests():
        rows=json.loads(get(root+"/pulls?state=open&sort=updated&direction=desc&per_page=20",524288,accept))
        if type(rows) is not list or len(rows)>20: raise ValueError("pulls")
        return [{"number":r["number"],"draft":r["draft"],"updated_at":r["updated_at"],"base":r["base"]["ref"]} for r in rows if r.get("state")=="open" and r.get("base",{}).get("repo",{}).get("full_name")==REPO]
    def release():
        r=json.loads(get(root+"/releases/latest",131072,accept))
        if r.get("draft") or r.get("prerelease"): raise ValueError("release")
        return {"id":r["id"],"tag":r["tag_name"],"published_at":r["published_at"]}
    def main_head():
        r=json.loads(get(root+"/commits/main",524288,accept))
        return {"sha":r["sha"]}
    def census_artifact():
        # Inventory only. Never download or certify an artifact.
        payload=json.loads(get(root+"/actions/workflows/ci.yml/runs?branch=main&per_page=1",262144,accept))
        rows=payload["workflow_runs"]
        if type(rows) is not list or len(rows)!=1: raise ValueError("census-ci")
        r=rows[0]
        rid,attempt,sha=r["id"],r["run_attempt"],r["head_sha"]
        if (r.get("path","").split("@",1)[0]!=".github/workflows/ci.yml"
            or r.get("repository",{}).get("full_name")!=REPO
            or r.get("head_repository",{}).get("full_name")!=REPO
            or r.get("head_branch")!="main" or r.get("event") not in ("push","workflow_dispatch")
            or type(rid) is not int or rid<=0 or type(attempt) is not int or attempt<=0
            or not isinstance(sha,str) or not re.fullmatch("[a-f0-9]{40}",sha)):
            raise ValueError("census-run")
        state=r.get("conclusion") if r.get("status")=="completed" else "pending"
        if state not in ("success","failure","cancelled","timed_out","pending"): state="unknown"
        result={"run_id":rid,"attempt":attempt,"sha":sha,"ci_state":state,"artifact_state":"unknown","artifact_id":None}
        if state!="success": return result
        listing=json.loads(get(root+f"/actions/runs/{rid}/artifacts?per_page=100",524288,accept))
        items=listing["artifacts"]
        if type(items) is not list or listing.get("total_count")!=len(items) or len(items)>100: return result
        name=f"census-release-offline_contracts-{rid}-{attempt}"
        matches=[a for a in items if type(a) is dict and a.get("name")==name]
        if not matches: result["artifact_state"]="missing"
        elif len(matches)==1:
            a=matches[0]
            binding=a.get("workflow_run",{})
            if (type(a.get("id")) is int and a["id"]>0 and type(binding) is dict
                and binding.get("id")==rid and binding.get("head_sha")==sha and binding.get("head_branch")=="main"
                and binding.get("repository_id")==1472601840 and binding.get("head_repository_id")==1472601840):
                if a.get("expired") is True: result["artifact_state"]="expired"
                elif a.get("expired") is False and isinstance(a.get("digest"),str) and re.fullmatch("sha256:[a-f0-9]{64}",a["digest"]):
                    result.update(artifact_state="listed",artifact_id=a["id"])
        return result
    def store_artifacts():
        # Bounded scan (10 runs): listing presence in this window only; an
        # absent run proves nothing. 10 small rows stay within the 16 KiB
        # write cap enforced by write() for the slow P1 object.
        rows=json.loads(get(root+"/actions/workflows/bpr-release-artifact.yml/runs?branch=main&per_page=10",262144,accept))["workflow_runs"]
        if type(rows) is not list or len(rows)>10: raise ValueError("store-runs")
        out=[]
        for r in rows:
            if type(r) is not dict: continue
            match=re.fullmatch(r"BPR release artifact ([a-f0-9]{40})",r.get("display_title",""))
            rid,attempt,builder=r.get("id"),r.get("run_attempt"),r.get("head_sha")
            if (not match or r.get("path","").split("@",1)[0]!=".github/workflows/bpr-release-artifact.yml"
                or r.get("repository",{}).get("id")!=1472601840 or r.get("head_repository",{}).get("id")!=1472601840
                or r.get("head_branch")!="main" or r.get("event")!="workflow_dispatch"
                or not all(type(v) is int and 0<v<10**16 for v in (rid,attempt))
                or not isinstance(builder,str) or not re.fullmatch("[a-f0-9]{40}",builder)): continue
            sha=match[1]
            state=r.get("conclusion") if r.get("status")=="completed" else "pending"
            if state not in ("success","failure","cancelled","timed_out","pending"): state="unknown"
            row={"sha":sha,"builder_sha":builder,"run_id":rid,"attempt":attempt,"publisher_state":state,
                 "artifact_state":"unknown","artifact_id":None,"github_digest":None,"expires_at":None}
            out.append(row)
            if state!="success": continue
            def inventory():
                listing=json.loads(get(root+f"/actions/runs/{rid}/artifacts?per_page=100",524288,accept))
                items=listing["artifacts"]
                if type(items) is not list or listing.get("total_count")!=len(items) or len(items)>100: return
                matches=[a for a in items if type(a) is dict and a.get("name")==f"bpr-release-{sha}-{rid}-{attempt}"]
                if not matches: row["artifact_state"]="missing"; return
                if len(matches)!=1: return
                a=matches[0]; binding=a.get("workflow_run")
                if (type(a.get("id")) is not int or not 0<a["id"]<10**16 or type(binding) is not dict
                    or binding.get("id")!=rid or binding.get("head_sha")!=builder or binding.get("head_branch")!="main"
                    or binding.get("repository_id")!=1472601840 or binding.get("head_repository_id")!=1472601840): return
                expiry=dt.datetime.fromisoformat(a["expires_at"])
                if expiry.tzinfo is None: return
                if a.get("expired") is True or expiry<=now: row["artifact_state"]="expired"; return
                d=a.get("digest")
                if a.get("expired") is False and isinstance(d,str) and re.fullmatch("sha256:[a-f0-9]{64}",d):
                    row.update(artifact_state="listed",artifact_id=a["id"],github_digest=d,expires_at=expiry.isoformat())
            optional(inventory)
        return out
    return {"captured":now.isoformat(),"pulls":optional(pull_requests),"release":optional(release),"main":optional(main_head),"census_artifact":optional(census_artifact),"store_artifacts":optional(store_artifacts)}

def agents():
    a={"scope":"qa","schedule":"unknown","executions":None,"alarms":{}}
    r=optional(lambda:client("scheduler").get_schedule(Name="bakata-bba-qa-daily",GroupName="default"))
    if r and r.get("Target",{}).get("Arn")==MACHINE and r.get("State") in ("ENABLED","DISABLED"): a["schedule"]=r["State"]
    r=optional(lambda:client("stepfunctions").list_executions(stateMachineArn=MACHINE,maxResults=10))
    if r:
        rows=r["executions"]
        if len(rows)<=10 and all(x["stateMachineArn"]==MACHINE and x["status"] in STATES for x in rows):
            a["executions"]={"sample_count":len(rows),"counts":{s:sum(x["status"]==s for x in rows) for s in STATES},"latest_start":rows[0]["startDate"].isoformat() if rows else None}
    r=optional(lambda:client("cloudwatch").describe_alarms(AlarmNames=list(ALARMS)))
    if r: a["alarms"]={ALARMS[x["AlarmName"]]:x["StateValue"] for x in r["MetricAlarms"] if x["AlarmName"] in ALARMS and x["StateValue"] in ("OK","ALARM","INSUFFICIENT_DATA")}
    return a

def backup_verification(s,prefix,now):
    # Bounded receipt reads only (never backup payloads); the canonical
    # backup_receipts parser is used when importable, otherwise an identical
    # fail-closed fallback (the packaged Lambda inlines no extra module).
    # Every failure (permission, checksum, size, shape) degrades to unknown.
    # Log the exception class only on failure: diagnosable, never the
    # message/payload (which may carry object data). Still fail-closed.
    def read(name):
        try:return decode_object(s.get_object(Bucket=BACKUP,Key=prefix+name,ExpectedBucketOwner=ACCOUNT,ChecksumMode="ENABLED"))
        except Exception as e:print(type(e).__name__);return None
    r,d=read("receipt.json"),read("restore-drill-receipt.json")
    try:
        import backup_receipts as br
        return br.combine(br.remote_receipt(r,now),br.restore_receipt(d))
    except Exception:pass
    if type(r) is not dict or r.get("schema")!="bakata-remote-backup-v1" or r.get("candidate")!="bakata-prod-4gb" or type(r.get("objects")) is not dict:r={}
    o=r.get("objects") or {}
    ok=bool(r) and all(type(o.get(n)) is dict and type(o[n].get("bytes")) is int and 0<o[n]["bytes"]<=10**12 and isinstance(o[n].get("sha256"),str) and re.fullmatch("[a-f0-9]{64}",o[n]["sha256"]) and isinstance(o[n].get("version"),str) and o[n]["version"] for n in FILES|{"restore-drill-receipt.json"})
    m=re.fullmatch(r"backup-([0-9]{8}T[0-9]{6}Z)",str(r.get("backup") or ""))
    c=None
    if m:
        try:c=dt.datetime.strptime(m.group(1),"%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
        except ValueError:c=None
    aware=isinstance(now,dt.datetime) and now.tzinfo is not None
    f="fresh" if c and aware and dt.timedelta(0)<=now-c<=dt.timedelta(hours=24) else "stale" if c and aware else "unknown"
    v=d if type(d) is dict and d.get("schema")=="bakata-candidate-backup-restore-v1" and d.get("candidate")=="bakata-prod-4gb" and d.get("deployment_authorized") is False and d.get("production_activated") is False and d.get("network")=="none" and type(d.get("restored_table_count")) is int and 0<d["restored_table_count"]<=10000 and type(d.get("restored_file_count")) is int and 0<d["restored_file_count"]<=10**7 else {}
    return {"availability":"listed" if r else "unknown","integrity":"verified" if ok else "unknown","freshness":f,"restore":"verified-disposable" if v and v.get("status")=="verified-disposable-restore" else "unknown","captured":c.isoformat() if c else None,"source_commit":r["source_commit"] if isinstance(r.get("source_commit"),str) and re.fullmatch("[a-f0-9]{40}",r["source_commit"]) else None,"restore_tables":v.get("restored_table_count"),"restore_files":v.get("restored_file_count")}

def backup(now=None):
    # Off-host copies of the 4GB production backup. The source is reported so
    # the portal can show its age; object presence never proves a restore.
    # Verification reads only the bounded receipts of the latest complete
    # group (and of the latest attempt when it differs); a missing or
    # malformed receipt degrades verification to unknown, never inventory.
    now=now or dt.datetime.now(dt.timezone.utc)
    source={"bucket":BACKUP,"prefix":BACKUP_PREFIX}
    s=client("s3")
    args={"Bucket":BACKUP,"ExpectedBucketOwner":ACCOUNT}
    r=s.list_objects_v2(**args,Prefix=BACKUP_PREFIX,Delimiter="/",MaxKeys=500)
    if r.get("IsTruncated"): raise ValueError("pagination")
    groups=[x["Prefix"] for x in r.get("CommonPrefixes",[]) if re.fullmatch(re.escape(BACKUP_PREFIX)+r"backup-[0-9]{8}T[0-9]{6}Z/",x["Prefix"])]
    expected=len(FILES)+1
    if not groups:
        return {"state":"missing","count":0,"latest":None,"latest_attempt":None,"latest_complete":None,"files":0,"expected":expected,"bytes":0,"integrity":"not-verified","restore":"not-verified","verification":None,"latest_attempt_verification":None,"source":source}
    def group_info(prefix):
        listed=s.list_objects_v2(**args,Prefix=prefix,MaxKeys=100)
        if listed.get("IsTruncated"): raise ValueError("pagination")
        sizes={x["Key"][len(prefix):]:x["Size"] for x in listed.get("Contents",[])}
        checksum=next((name for name in CHECKSUMS if sizes.get(name,0)>0),None)
        complete=set(FILES).issubset(sizes) and checksum is not None and all(sizes[name]>0 for name in FILES)
        return {"complete":complete,"stamp":dt.datetime.strptime(prefix,BACKUP_PREFIX+"backup-%Y%m%dT%H%M%SZ/").replace(tzinfo=dt.timezone.utc),"files":len(FILES.intersection(sizes))+(1 if checksum else 0),"bytes":sum(sizes.values())}
    latest_prefix=max(groups)
    latest=group_info(latest_prefix)
    latest_complete=None;complete_prefix=None
    for prefix in sorted(groups,reverse=True):
        info=latest if prefix==latest_prefix else group_info(prefix)
        if info["complete"]:
            latest_complete=info["stamp"];complete_prefix=prefix; break
    verification=optional(lambda:backup_verification(s,complete_prefix,now)) if complete_prefix else None
    attempt_verification=optional(lambda:backup_verification(s,latest_prefix,now)) if complete_prefix!=latest_prefix else None
    return {"state":"inventory-complete" if latest["complete"] else "incomplete","count":len(groups),"latest":latest["stamp"].isoformat(),"latest_attempt":latest["stamp"].isoformat(),"latest_complete":latest_complete.isoformat() if latest_complete else None,"files":latest["files"],"expected":expected,"bytes":latest["bytes"],"integrity":verification["integrity"] if verification else "not-verified","restore":verification["restore"] if verification else "not-verified","verification":verification,"latest_attempt_verification":attempt_verification,"source":source}

def costs(today):
    start=today.replace(day=1)
    if start==today: return None
    row=client("ce").get_cost_and_usage(TimePeriod={"Start":str(start),"End":str(today)},Granularity="DAILY",Metrics=["UnblendedCost"],GroupBy=[{"Type":"DIMENSION","Key":"SERVICE"}])
    rows=row["ResultsByTime"]
    if row.get("NextPageToken") or len(rows)!=(today-start).days: raise ValueError("period")
    by={}
    daily=[]
    estimated=False
    for i,day in enumerate(rows):
        stamp=start+dt.timedelta(days=i)
        if day["TimePeriod"]!={"Start":str(stamp),"End":str(stamp+dt.timedelta(days=1))} or type(day["Estimated"]) is not bool:
            raise ValueError("period")
        estimated=estimated or day["Estimated"]
        grouped={}
        for g in day["Groups"]:
            m=g["Metrics"]["UnblendedCost"]; v=decimal.Decimal(m["Amount"])
            if not v.is_finite() or m["Unit"]!="USD": raise ValueError("cost")
            label=SERVICES.get(g["Keys"][0],"other")
            grouped[label]=grouped.get(label,decimal.Decimal(0))+v
        amounts={k:int((v*1000000).quantize(decimal.Decimal(1))) for k,v in grouped.items()}
        if any(abs(v)>10**14 for v in amounts.values()): raise ValueError("amount")
        for k,v in amounts.items(): by[k]=by.get(k,0)+v
        daily.append({"date":str(stamp),"usd_micros":sum(amounts.values()),"estimated":day["Estimated"]})
    if not by: by={"other":0}
    values=[{"service":k,"usd_micros":v} for k,v in sorted(by.items())]
    return {"start":str(start),"end_exclusive":str(today),"estimated":estimated,"scope":"account","metric":"UnblendedCost","usd_micros":sum(x["usd_micros"] for x in values),"services":values,"daily":daily}

def cached_cost(now):
    x=read("billing")
    if x.get("schema")!="bakata-control-billing-v1" or not 0<=(now-dt.datetime.fromisoformat(x["captured"])).total_seconds()<=108000: return None
    c=x.get("costs")
    if not c or c.get("start")!=str(now.date().replace(day=1)) or c.get("end_exclusive") not in (str(now.date()),str(now.date()-dt.timedelta(days=1))): return None
    return dict(c,billing_captured=x["captured"])

def handler(event,context):
    now=dt.datetime.now(dt.timezone.utc)
    mode=os.environ["MODE"]
    captured=now.isoformat(timespec="seconds")
    if mode=="fast":
        host=optional(lambda:fresh_host(now),{})
        host["storefront"]=probe()
        host["woo_store_api"]=probe(True)
        workflows=optional(ci,[])
        a=agents()
        write("p0",{"schema":"bakata-control-p0-v1","captured":captured,"production":host,"workflows":workflows})
        write("p2",{"schema":"bakata-control-p2-v1","captured":captured,"agents":a})
        if not host.get("commit") or len(workflows)!=3 or a["executions"] is None or a["schedule"]=="unknown" or len(a["alarms"])!=4: raise RuntimeError("partial-fast-evidence")
    elif mode=="slow":
        b=optional(backup)
        c=optional(lambda:cached_cost(now))
        repo=optional(lambda:repository_activity(now))
        write("p1",{"schema":"bakata-control-p1-v1","captured":captured,"backup":b,"costs":c,"repository":repo,"release":{"decision":"blocked","reason":"no-promotion-manifest"}})
        if not b: raise RuntimeError("partial-backup-evidence")
    elif mode=="billing":
        c=costs(now.date())
        write("billing",{"schema":"bakata-control-billing-v1","captured":captured,"costs":c})
    else: raise ValueError("mode")
    return {"state":"published","mode":mode}

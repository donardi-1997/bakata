#!/usr/bin/env python3
"""Fixed production observation; assume only the evidence writer role, no persistent new keys."""
import base64
import datetime as dt
import hashlib
import json
import os
import time
from pathlib import Path
import re
import subprocess
import boto3
from botocore.config import Config

ACCOUNT="765761474007"
REGION="us-east-1"
BUCKET="bakata-control-storage-packagebucket-e2v3ayi3y7c3"
KEY="observability/host/current.json"
ROLE="arn:aws:iam::765761474007:role/bakata-control-host-evidence"
SOURCE="arn:aws:sts::765761474007:assumed-role/BakataDevSSMRole/mi-03c850e1e5e8f0cc5"
CONFIG=Config(connect_timeout=3,read_timeout=5,retries={"total_max_attempts":1})
HOST_COMMAND=r'''set -eu
test "$(hostname -s)" = ip-172-26-1-7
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
'''

# Fixed aggregate only; no WordPress bootstrap, product payloads or credential output.
# Recognize the default configured table prefix; unsupported configurations fail closed.
CATALOG_COMMAND=r'''set -eu
test "$(hostname -s)" = ip-172-26-1-7
test -f /run/lock/bakata-deploy.lock
test ! -L /run/lock/bakata-deploy.lock
test "$(stat -c %u /run/lock/bakata-deploy.lock)" = 0
exec 9</run/lock/bakata-deploy.lock
flock -s -n 9
test ! -e /var/lib/bakata-production-release/in-progress
test ! -L /var/lib/bakata-production-release/in-progress
docker exec bakata-wordpress-1 sh -ec '
    test "${WORDPRESS_TABLE_PREFIX:-wp_}" = wp_
    q=$(printf "\\047")
    grep -Fxq "\$table_prefix = getenv_docker(${q}WORDPRESS_TABLE_PREFIX${q}, ${q}wp_${q});" /var/www/html/wp-config.php ||
    grep -Fxq "\$table_prefix = ${q}wp_${q};" /var/www/html/wp-config.php
'
docker exec bakata-db-1 sh -ec '
    test -n "$MARIADB_USER" && test -n "$MARIADB_PASSWORD" && test -n "$MARIADB_DATABASE"
    export MYSQL_PWD="$MARIADB_PASSWORD"
    exec mariadb --protocol=socket --connect-timeout=2 --user="$MARIADB_USER" --database="$MARIADB_DATABASE" --batch --raw --skip-column-names --execute="START TRANSACTION READ ONLY; SET STATEMENT max_statement_time=1 FOR SELECT COUNT(DISTINCT identity), COUNT(*), MAX(observed_at) FROM wp_bakata_visible_catalog; ROLLBACK;"
'
'''

# Fixed second aggregate, optional and isolated from basic inventory.
# Cohort: latest local observation per identity, not an all-time conversion funnel.
FUNNEL_SQL="WITH latest AS (SELECT t.identity,t.observed_at,t.digest,t.payload FROM wp_bakata_visible_catalog t JOIN (SELECT identity,MAX(observed_at) AS latest_at FROM wp_bakata_visible_catalog GROUP BY identity) l ON l.identity=t.identity AND l.latest_at=t.observed_at), flags AS (SELECT l.identity,l.observed_at,l.digest,CASE WHEN l.observed_at BETWEEN CONCAT(DATE_FORMAT(UTC_TIMESTAMP()-INTERVAL 24 HOUR,0x25592d256d2d25645425483a25693a2573),0x2e3030305a) AND CONCAT(DATE_FORMAT(UTC_TIMESTAMP(),0x25592d256d2d25645425483a25693a2573),0x2e3939395a) AND CAST(JSON_VALUE(l.payload,0x242e646973706c61795f73746f636b) AS SIGNED)>0 AND JSON_VALUE(l.payload,0x242e646973706c61795f7072696365) IS NOT NULL THEN 1 ELSE 0 END AS eligible,CASE WHEN l.observed_at < CONCAT(DATE_FORMAT(UTC_TIMESTAMP()-INTERVAL 24 HOUR,0x25592d256d2d25645425483a25693a2573),0x2e3030305a) THEN 1 ELSE 0 END AS stale,CASE WHEN l.observed_at > CONCAT(DATE_FORMAT(UTC_TIMESTAMP(),0x25592d256d2d25645425483a25693a2573),0x2e3939395a) THEN 1 ELSE 0 END AS future,CASE WHEN CAST(JSON_VALUE(l.payload,0x242e646973706c61795f73746f636b) AS SIGNED)=0 THEN 1 ELSE 0 END AS stock_zero,CASE WHEN (CAST(JSON_VALUE(l.payload,0x242e646973706c61795f73746f636b) AS SIGNED) IS NULL OR CAST(JSON_VALUE(l.payload,0x242e646973706c61795f73746f636b) AS SIGNED)<0) THEN 1 ELSE 0 END AS stock_unknown,CASE WHEN JSON_VALUE(l.payload,0x242e646973706c61795f7072696365) IS NULL THEN 1 ELSE 0 END AS price_missing FROM latest l), cohorts AS (SELECT f.identity,f.eligible,f.stale,f.future,f.stock_zero,f.stock_unknown,f.price_missing,EXISTS(SELECT 1 FROM wp_bakata_observed_research r WHERE r.identity=f.identity AND r.observed_at=f.observed_at AND r.observation_digest=f.digest AND r.state=0x70656e64696e675f696e746567726174696f6e) AS requested,EXISTS(SELECT 1 FROM wp_bakata_observed_research r JOIN wp_bakata_research_attempt a ON a.request_id=r.request_id WHERE r.identity=f.identity AND r.observed_at=f.observed_at AND r.observation_digest=f.digest AND r.state=0x70656e64696e675f696e746567726174696f6e AND a.state=0x636f6d706c65746564) AS completed,EXISTS(SELECT 1 FROM wp_bakata_observed_research r JOIN wp_bakata_research_attempt a ON a.request_id=r.request_id WHERE r.identity=f.identity AND r.observed_at=f.observed_at AND r.observation_digest=f.digest AND r.state=0x70656e64696e675f696e746567726174696f6e AND a.state=0x7265736572766564) AS reserved,EXISTS(SELECT 1 FROM wp_bakata_observed_research r JOIN wp_bakata_research_attempt a ON a.request_id=r.request_id WHERE r.identity=f.identity AND r.observed_at=f.observed_at AND r.observation_digest=f.digest AND r.state=0x70656e64696e675f696e746567726174696f6e AND a.state=0x756e6365727461696e) AS uncertain,EXISTS(SELECT 1 FROM wp_bakata_observed_market m WHERE m.identity=f.identity AND m.observed_at=f.observed_at AND m.observation_digest=f.digest) AS manual FROM flags f) SELECT COUNT(*),COALESCE(SUM(eligible),0),COALESCE(SUM(requested),0),COALESCE(SUM(completed),0),COALESCE(SUM(reserved),0),COALESCE(SUM(uncertain),0),COALESCE(SUM(manual),0),COALESCE(SUM(stale),0),COALESCE(SUM(future),0),COALESCE(SUM(stock_zero),0),COALESCE(SUM(stock_unknown),0),COALESCE(SUM(price_missing),0) FROM cohorts"
FUNNEL_COMMAND=CATALOG_COMMAND.replace(
    "SELECT COUNT(DISTINCT identity), COUNT(*), MAX(observed_at) FROM wp_bakata_visible_catalog",
    FUNNEL_SQL)
FUNNEL_FIELDS=("products","review","requested","completed","reserved","uncertain","manual")
RETENTION_FIELDS=("stale","future","stock_zero","stock_unknown","price_missing")

def parse_funnel(raw,now,products):
    fields=raw.rstrip("\n").split("\t")
    if len(fields)!=len(FUNNEL_FIELDS)+len(RETENTION_FIELDS) or not all(re.fullmatch(r"[0-9]{1,10}",v) for v in fields):
        raise ValueError("funnel shape")
    counts=dict(zip(FUNNEL_FIELDS,map(int,fields)))
    if counts["products"]!=products or not all(0<=v<=products for v in counts.values()):
        raise ValueError("funnel cohort")
    if sum(counts[k] for k in ("completed","reserved","uncertain"))>counts["requested"]:
        raise ValueError("funnel states")
    retained=products-counts["review"]
    reasons=dict(zip(RETENTION_FIELDS,map(int,fields[len(FUNNEL_FIELDS):])))
    if (any(not 0<=v<=retained for v in reasons.values())
            or sum(reasons.values())<retained
            or reasons["stale"]+reasons["future"]>retained
            or reasons["stock_zero"]+reasons["stock_unknown"]>retained):
        raise ValueError("retention counts")
    return dict(counts,captured=now.isoformat(),basis="latest-observation",reasons=reasons)

def funnel_metrics(catalog):
    try:
        row=subprocess.run(["/bin/bash","-c",FUNNEL_COMMAND],check=True,capture_output=True,timeout=5,text=True)
        return parse_funnel(row.stdout,dt.datetime.now(dt.timezone.utc),catalog["products"])
    except (OSError,ValueError,OverflowError,subprocess.SubprocessError):
        return None

def parse_catalog(raw,now):
    parts=raw.rstrip("\n").split("\t")
    if len(parts)!=3 or not all(re.fullmatch(r"[0-9]{1,10}",x) for x in parts[:2]):
        raise ValueError("catalog")
    products,observations=map(int,parts[:2])
    if not 0<=products<=observations<=10**9 or bool(products)!=bool(observations):
        raise ValueError("catalog counts")
    latest=None
    if observations:
        latest=dt.datetime.fromisoformat(parts[2].replace("Z","+00:00"))
        if latest.tzinfo is None or latest>now+dt.timedelta(seconds=30):
            raise ValueError("catalog timestamp")
    elif parts[2]!="NULL":
        raise ValueError("catalog empty")
    return {"source":"wp-visible-catalog","scope":"production","mode":"observed-visible",
            "captured":now.isoformat(),"products":products,"observations":observations,
            "latest_observation":latest.isoformat() if latest else None}

def catalog_metrics(host):
    if not (host.get("tracked")=="clean" and host.get("mounts")=="verified" and host.get("release_marker")=="clear"
            and host.get("wordpress")=="healthy" and host.get("database")=="healthy"):
        return None
    try:
        row=subprocess.run(["/bin/bash","-c",CATALOG_COMMAND],check=True,capture_output=True,timeout=5,text=True)
        return parse_catalog(row.stdout,dt.datetime.now(dt.timezone.utc))
    except (OSError,ValueError,OverflowError,subprocess.SubprocessError):
        return None

def parse_host(raw):
    keys={"commit","tracked","wp","db","mounts","release_marker"}
    rows={}
    for line in raw.splitlines():
        k,sep,v=line.partition("=")
        if not sep or k not in keys or k in rows:
            raise ValueError("invalid-host-evidence")
        rows[k]=v
    if set(rows)!=keys or not re.fullmatch(r"[a-f0-9]{40}",rows["commit"]):
        raise ValueError("invalid-host-evidence")
    return {"commit":rows["commit"],"tracked":"clean" if rows["tracked"]=="clean" else "unknown",
            "mounts":"verified" if rows["mounts"]=="verified" else "unknown",
            "release_marker":"clear" if rows["release_marker"]=="clear" else "unknown",
            "wordpress":rows["wp"] if rows["wp"] in ("healthy","unhealthy") else "unknown",
            "database":rows["db"] if rows["db"] in ("healthy","unhealthy") else "unknown"}


def cpu_ticks():
    fields=Path("/proc/stat").read_text().splitlines()[0].split()
    if fields[0]!="cpu" or len(fields)<9:
        raise ValueError("cpu")
    values=list(map(int,fields[1:9]))
    return sum(values),values[3]+values[4]

def percent(used,total):
    if type(used) is not int or type(total) is not int or not 0<=used<=total or total<=0:
        raise ValueError("ratio")
    return (100*used+total//2)//total

def cpu_percent():
    before,idle_before=cpu_ticks()
    time.sleep(1)
    after,idle_after=cpu_ticks()
    return percent((after-before)-(idle_after-idle_before),after-before)

def memory_percent():
    rows={}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key,_,value=line.partition(":")
        if key in ("MemTotal","MemAvailable"):
            fields=value.split()
            if len(fields)!=2 or fields[1]!="kB": raise ValueError("memory")
            rows[key]=int(fields[0])
    return percent(rows["MemTotal"]-rows["MemAvailable"],rows["MemTotal"])

def root_disk_percent():
    fs=os.statvfs("/")
    return percent(fs.f_blocks-fs.f_bfree,fs.f_blocks-fs.f_bfree+fs.f_bavail)

def uptime_seconds():
    value=int(float(Path("/proc/uptime").read_text().split()[0]))
    if not 0<=value<=3153600000: raise ValueError("uptime")
    return value

def resource_metrics():
    # Independent optional observations; never publish raw /proc data.
    result={}
    for name,fn in (("cpu_pct",cpu_percent),("memory_pct",memory_percent),
                    ("root_disk_pct",root_disk_percent),("uptime_seconds",uptime_seconds)):
        try:
            result[name]=fn()
        except (OSError,ValueError,IndexError,KeyError,OverflowError):
            continue
    return result

def main():
    try:
        now=dt.datetime.now(dt.timezone.utc)
        row=subprocess.run(["/bin/bash","-c",HOST_COMMAND],check=True,capture_output=True,timeout=20,text=True)
        host=parse_host(row.stdout)
        host["resources"]=dict(resource_metrics(),captured=now.isoformat())
        catalog=catalog_metrics(host)
        if catalog is not None:
            host["catalog"]=catalog
            funnel=funnel_metrics(catalog)
            if funnel is not None: catalog["funnel"]=funnel
        session=boto3.Session()
        sts=session.client("sts",region_name=REGION,config=CONFIG)
        if sts.get_caller_identity()["Arn"]!=SOURCE:
            raise ValueError("unexpected-source-identity")
        c=sts.assume_role(RoleArn=ROLE,RoleSessionName="control-host-evidence",DurationSeconds=900)["Credentials"]
        s3=boto3.client("s3",region_name=REGION,config=CONFIG,aws_access_key_id=c["AccessKeyId"],
                        aws_secret_access_key=c["SecretAccessKey"],aws_session_token=c["SessionToken"])
        data={"schema":"bakata-control-host-v1","captured":now.isoformat(),"production":host}
        raw=json.dumps(data,sort_keys=True,separators=(",",":")).encode()
        digest=base64.b64encode(hashlib.sha256(raw).digest()).decode()
        if len(raw)>2048: raise ValueError("oversized")
        r=s3.put_object(Bucket=BUCKET,Key=KEY,Body=raw,ExpectedBucketOwner=ACCOUNT,
                        ServerSideEncryption="AES256",ContentType="application/json",ChecksumSHA256=digest,
                        ChecksumAlgorithm="SHA256")
        if not r.get("VersionId") or r["VersionId"]=="null" or r.get("ChecksumSHA256")!=digest:
            raise ValueError("publication-unverified")
        print("host-evidence-published")
        return 0
    except Exception:
        # Do not write credentials, command output or arbitrary exceptions to journal.
        print("host-evidence-unavailable")
        return 2

if __name__=="__main__":
    raise SystemExit(main())

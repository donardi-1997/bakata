#!/usr/bin/env python3
"""Fixed production observation; assume only the evidence writer role, no persistent new keys."""
import base64
import datetime as dt
import hashlib
import json
import os
import socket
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
# The caller is the SSM-managed production host itself. Its role and managed
# instance id are discovered from STS; the evidence-role trust is the binding
# that restricts assumption to this host. No host identity is hardcoded here.
SOURCE_ROLE="BakataProdSSMRole"
MANAGED_NODE=re.compile(r"mi-[0-9a-f]{17}")
HOST_NAME=re.compile(r"ip-[0-9]{1,3}-[0-9]{1,3}-[0-9]{1,3}-[0-9]{1,3}")
CONFIG=Config(connect_timeout=3,read_timeout=5,retries={"total_max_attempts":1})
HOST_COMMAND=r'''set -eu
test "$(hostname -s)" = @HOST@
lock=/run/lock/bakata-candidate-ops.lock
test -f "$lock"
test ! -L "$lock"
test "$(stat -c %u "$lock")" = 0
exec 9<"$lock"
if flock -s -n 9; then
  if [ -e /var/lib/bakata/production/installation-in-progress ] || [ -L /var/lib/bakata/production/installation-in-progress ]; then echo release_marker=present; else echo release_marker=clear; fi
else
  echo release_marker=present
fi
wp=
db=
for container in $(docker ps -q); do
  if docker inspect --format '{{range .Mounts}}{{.Destination}} {{end}}' "$container" | grep -qw /var/www/html; then
    test -z "$wp" || exit 3
    wp=$container
  fi
done
test -n "$wp"
for container in $(docker ps -q); do
  case "$(docker inspect --format '{{.Config.Image}}' "$container")" in
    *mariadb*|*mysql*) test -z "$db" || exit 3; db=$container ;;
  esac
done
test -n "$db"
related=
wp_networks=$(docker inspect --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}}{{"\n"}}{{end}}' "$wp")
db_networks=$(docker inspect --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}}{{"\n"}}{{end}}' "$db")
for network in $wp_networks; do
  if printf '%s\n' "$db_networks" | grep -Fqx "$network"; then related=verified; fi
done
test "$related" = verified
mounted_targets=$(docker inspect --format '{{range .Mounts}}{{if not .RW}}{{.Source}}{{"\n"}}{{end}}{{end}}' "$wp" | grep -E '^/srv/bakata/releases/[0-9a-f]{40}-' | sed -E 's#^(/srv/bakata/releases/[0-9a-f]{40}-[0-9a-f]+).*#\1#' | sort -u || true)
count=$(printf '%s\n' "$mounted_targets" | grep -c . || true)
mounted=$(printf '%s\n' "$mounted_targets" | sed -E 's#^/srv/bakata/releases/([0-9a-f]{40})-.*#\1#' | sort -u || true)
if [ -L /srv/bakata/current ]; then
  target=$(readlink -f /srv/bakata/current)
  case "$target" in
    /srv/bakata/releases/*)
      sha=$(basename "$target" | cut -d- -f1)
      if printf '%s' "$sha" | grep -Eqx '[0-9a-f]{40}'; then printf 'commit=%s\n' "$sha"; else echo commit=unknown; fi
      if [ "$count" = 1 ] && printf '%s\n' "$mounted_targets" | grep -Fqx "$target"; then echo pointer=verified; else echo pointer=unknown; fi
      ;;
    *) echo commit=unknown; echo pointer=unknown ;;
  esac
else
  if [ "$count" = 1 ]; then printf 'commit=%s\n' "$mounted"; fi
  echo pointer=unknown
fi
echo tracked=dirty_or_unknown
wp_http=$(python3 -c '
import urllib.request, urllib.error
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None
try:
    print(urllib.request.build_opener(NoRedirect).open("http://127.0.0.1:8080/", timeout=3).status)
except urllib.error.HTTPError as exc:
    print(exc.code)
' 2>/dev/null || true)
case "$wp_http" in
  2*|3*) echo wp=healthy ;;
  4*|5*) echo wp=unhealthy ;;
  *) echo wp=unknown ;;
esac
db_ping=$(docker exec "$db" sh -c 'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" mariadb-admin --protocol=socket --user=root ping 2>&1; printf "ping_exit=%s\n" "$?"' 2>/dev/null || printf 'exec_failed\n')
if printf '%s\n' "$db_ping" | grep -q "mysqld is alive"; then
  echo db=healthy
else
  db_code=$(printf '%s\n' "$db_ping" | sed -n 's/.*ping_exit=\([0-9][0-9]*\).*/\1/p' | head -n 1)
  if [ -n "$db_code" ] && [ "$db_code" != 0 ] && [ "$db_code" != 127 ]; then echo db=unhealthy; else echo db=unknown; fi
fi
if docker inspect --format '{{range .Mounts}}{{if not .RW}}{{.Source}}{{"\n"}}{{end}}{{end}}' "$wp" | grep -q '^/srv/bakata/releases/'; then echo mounts=verified; else echo mounts=unknown; fi
wp_name=$(docker inspect --format '{{.Name}}' "$wp" 2>/dev/null | sed 's|^/||' || true)
wp_status=$(docker inspect --format '{{.State.Status}}' "$wp" 2>/dev/null || true)
printf 'container_wordpress_name=%s\n' "${wp_name:-unknown}"
printf 'container_wordpress_status=%s\n' "${wp_status:-unknown}"
db_name=$(docker inspect --format '{{.Name}}' "$db" 2>/dev/null | sed 's|^/||' || true)
db_status=$(docker inspect --format '{{.State.Status}}' "$db" 2>/dev/null || true)
printf 'container_mariadb_name=%s\n' "${db_name:-unknown}"
printf 'container_mariadb_status=%s\n' "${db_status:-unknown}"
proxy=
for container in $(docker ps -aq 2>/dev/null || true); do
  if [ "$container" != "$wp" ] && [ "$container" != "$db" ]; then
    case "$(docker inspect --format '{{.Config.Image}}' "$container" 2>/dev/null || true)" in
      *proxy*|*traefik*|*caddy*|*nginx*)
        if [ -z "$proxy" ]; then proxy=$container; else proxy=ambiguous; fi ;;
    esac
  fi
done
if [ -n "$proxy" ] && [ "$proxy" != ambiguous ]; then
  proxy_name=$(docker inspect --format '{{.Name}}' "$proxy" 2>/dev/null | sed 's|^/||' || true)
  proxy_status=$(docker inspect --format '{{.State.Status}}' "$proxy" 2>/dev/null || true)
else
  proxy_name=unknown; proxy_status=unknown
fi
printf 'container_proxy_name=%s\n' "${proxy_name:-unknown}"
printf 'container_proxy_status=%s\n' "${proxy_status:-unknown}"
'''

# Fixed aggregate only; no WordPress bootstrap, product payloads or credential output.
# Recognize the default configured table prefix; unsupported configurations fail closed.
CATALOG_COMMAND=r'''set -eu
test "$(hostname -s)" = @HOST@
lock=/run/lock/bakata-candidate-ops.lock
test -f "$lock"
test ! -L "$lock"
test "$(stat -c %u "$lock")" = 0
exec 9<"$lock"
flock -s -n 9
test ! -e /var/lib/bakata/production/installation-in-progress
test ! -L /var/lib/bakata/production/installation-in-progress
wp=
db=
for container in $(docker ps -q); do
  if docker inspect --format '{{range .Mounts}}{{.Destination}} {{end}}' "$container" | grep -qw /var/www/html; then
    test -z "$wp" || exit 3
    wp=$container
  fi
done
test -n "$wp"
for container in $(docker ps -q); do
  case "$(docker inspect --format '{{.Config.Image}}' "$container")" in
    *mariadb*|*mysql*) test -z "$db" || exit 3; db=$container ;;
  esac
done
test -n "$db"
related=
wp_networks=$(docker inspect --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}}{{"\n"}}{{end}}' "$wp")
db_networks=$(docker inspect --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}}{{"\n"}}{{end}}' "$db")
for network in $wp_networks; do
  if printf '%s\n' "$db_networks" | grep -Fqx "$network"; then related=verified; fi
done
test "$related" = verified
docker exec "$wp" sh -ec 'test "${WORDPRESS_TABLE_PREFIX:-wp_}" = wp_'
user=$(docker exec "$wp" printenv WORDPRESS_DB_USER)
name=$(docker exec "$wp" printenv WORDPRESS_DB_NAME)
password=$(docker exec "$wp" printenv WORDPRESS_DB_PASSWORD)
test -n "$user"
test -n "$name"
test -n "$password"
printf '%s\n' "$password" | docker exec -i -e MYSQL_USER="$user" -e MYSQL_DATABASE="$name" "$db" sh -ec '
    read -r p
    export MYSQL_PWD="$p"
    exec mariadb --protocol=socket --connect-timeout=2 --user="$MYSQL_USER" --database="$MYSQL_DATABASE" --batch --raw --skip-column-names --execute="START TRANSACTION READ ONLY; SET STATEMENT max_statement_time=1 FOR SELECT COUNT(DISTINCT identity), COUNT(*), MAX(observed_at) FROM wp_bakata_visible_catalog; ROLLBACK;"
'
'''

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

def catalog_metrics(host, command):
    # No mounted checkout exists, so "tracked" stays unknown; immutable release
    # mounts plus the shared operations lock cover that guarantee instead.
    if not (host.get("mounts")=="verified" and host.get("release_marker")=="clear"
            and host.get("wordpress")=="healthy" and host.get("database")=="healthy"):
        return None
    try:
        row=subprocess.run(["/bin/bash","-c",command],check=True,capture_output=True,timeout=5,text=True)
        return parse_catalog(row.stdout,dt.datetime.now(dt.timezone.utc))
    except (OSError,ValueError,OverflowError,subprocess.SubprocessError):
        return None

def caller_identity(sts):
    """Discover the SSM host identity; never trust an environment-supplied one."""
    arn=sts.get_caller_identity().get("Arn")
    prefix=f"arn:aws:sts::{ACCOUNT}:assumed-role/"
    if not isinstance(arn,str) or not arn.startswith(prefix):
        raise ValueError("unexpected-source-identity")
    role,sep,node=arn[len(prefix):].partition("/")
    if role!=SOURCE_ROLE or not sep or not MANAGED_NODE.fullmatch(node):
        raise ValueError("unexpected-source-identity")
    return arn,node

def local_hostname():
    name=socket.gethostname().split(".",1)[0]
    if not HOST_NAME.fullmatch(name):
        raise ValueError("unexpected-hostname")
    return name

CONTAINER_ROLES=("wordpress","mariadb","proxy")
CONTAINER_STATUSES=("running","paused","restarting","exited","dead","created")

def _container_row(rows,role):
    name=rows[f"container_{role}_name"]
    if name=="unknown" or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}",name):
        name=None
    status=rows[f"container_{role}_status"]
    if status not in CONTAINER_STATUSES:
        status="unknown"
    return {"name":name,"status":status}

def parse_host(raw):
    keys={"commit","pointer","tracked","wp","db","mounts","release_marker"}
    keys.update({f"container_{role}_{part}" for role in CONTAINER_ROLES for part in ("name","status")})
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
    if rows["pointer"] not in ("verified","unknown"):
        raise ValueError("invalid-host-evidence")
    return {"commit":commit if commit!="unknown" else None,
            "pointer":rows["pointer"],
            "tracked":"clean" if rows["tracked"]=="clean" else "unknown",
            "mounts":"verified" if rows["mounts"]=="verified" else "unknown",
            "release_marker":"clear" if rows["release_marker"]=="clear" else "unknown",
            "wordpress":rows["wp"] if rows["wp"] in ("healthy","unhealthy") else "unknown",
            "database":rows["db"] if rows["db"] in ("healthy","unhealthy") else "unknown",
            "containers":{role:_container_row(rows,role) for role in CONTAINER_ROLES}}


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
        hostname=local_hostname()
        row=subprocess.run(["/bin/bash","-c",HOST_COMMAND.replace("@HOST@",hostname)],
                           check=True,capture_output=True,timeout=20,text=True)
        host=parse_host(row.stdout)
        host["resources"]=dict(resource_metrics(),captured=now.isoformat())
        catalog=catalog_metrics(host,CATALOG_COMMAND.replace("@HOST@",hostname))
        if catalog is not None: host["catalog"]=catalog
        session=boto3.Session()
        sts=session.client("sts",region_name=REGION,config=CONFIG)
        _arn,node_id=caller_identity(sts)
        # Already-documented host identifiers (no secrets): publish them so
        # the portal can bind health to this exact host/node.
        host["hostname"]=hostname
        host["node_id"]=node_id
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

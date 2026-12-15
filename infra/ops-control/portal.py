"""Public login shell and separately authorized read-only overview Lambda."""
import datetime as dt
import json
import os
import re
from pathlib import Path

import bab_aggregate
import github_app
import release_center
import release_request_api
from bakata_ops_inventory import ENVIRONMENTS, REGION, environment_state, network_summary

ROOT = Path(__file__).resolve().parent
GROUP = "bakata-control-readers"
SCOPE = "bakata-control/read"
GITHUB_CACHE = Path("/tmp/bakata-release-center.json")
GITHUB_TTL_SECONDS = 600
GITHUB_MAX_BYTES = 1048576
GITHUB_TOKEN_CACHE = {}
GITHUB_AUTH_REASON = None
GITHUB_APP_PERMISSIONS = []
GITHUB_AUTH_REASONS = frozenset({
    "invalid-key", "unsupported-key", "invalid-installation-token",
    "expired-installation-token", "installation-permissions-not-read-only",
    "installation-repository-mismatch", "invalid-repository-selection",
    "invalid-app-id", "invalid-time", "invalid-installation", "invalid-token-expiry"})

def response(status, body, content_type="application/json", auth_origin=None):
    csp = "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; connect-src 'self'"
    if auth_origin:
        csp += " " + auth_origin
    csp += "; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
    return {"statusCode":status,"headers":{
        "Content-Type":content_type,"Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
        "Referrer-Policy":"no-referrer","Content-Security-Policy":csp,
        "X-Frame-Options":"DENY","Strict-Transport-Security":"max-age=31536000",
    },"body":json.dumps(body,ensure_ascii=False) if content_type=="application/json" else body}

def shell(event, context):
    # This Lambda has no Lightsail permissions. Never includes operating data.
    route = event.get("routeKey")
    origin = os.environ["AUTH_ORIGIN"]
    if route == "GET /":
        return response(200,(ROOT/"index.html").read_text(encoding="utf-8"),"text/html; charset=utf-8",origin)
    if route == "GET /app.js":
        return response(200,(ROOT/"app.js").read_text(encoding="utf-8"),"application/javascript; charset=utf-8",origin)
    if route == "GET /config.json":
        # Only API Gateway's domain context may select a configured origin.
        # Never reflect Host, forwarded headers, query strings or arbitrary URLs.
        domain = event.get("requestContext", {}).get("domainName")
        allowed = (os.environ["PORTAL_ORIGIN"], os.environ.get("CUSTOM_PORTAL_ORIGIN", ""))
        selected = next((value for value in allowed if value and value == "https://" + domain), None) if isinstance(domain, str) else None
        if selected is None:
            return response(403,{"error":"forbidden"})
        config={"origin":selected,"authOrigin":origin,"clientId":os.environ["CLIENT_ID"]}
        if os.environ.get("RELEASE_REQUESTS_ENABLED")=="true":
            config["releaseRequests"]=True
        if os.environ.get("MANAGED_LOGIN_LANGUAGE")=="es":
            config["loginLanguage"]="es"
        return response(200,config)
    return response(404,{"error":"not_found"})

def authorized(event):
    # API Gateway verifies JWT signature, expiry, issuer, audience and scope.
    # This defense-in-depth check restricts the caller to explicit readers.
    if event.get("routeKey") != "GET /api/overview":
        return False
    try:
        claims = event["requestContext"]["authorizer"]["jwt"]["claims"]
        groups = claims.get("cognito:groups")
        # API Gateway may serialize a single Cognito group as a string or array.
        reader = GROUP in release_request_api.groups_claim(groups)
        return (reader and claims.get("token_use")=="access"
                and claims.get("iss")==os.environ["ISSUER"]
                and claims.get("client_id")==os.environ["CLIENT_ID"]
                and SCOPE in claims.get("scope","").split()
                and isinstance(claims.get("sub"),str) and bool(claims["sub"]))
    except (KeyError, TypeError, AttributeError):
        return False

def pages(client, method, field):
    rows=[]
    token=None
    for _ in range(10):
        result=getattr(client,method)(**({"pageToken":token} if token else {}))
        batch=result[field]
        if not isinstance(batch,list):
            raise ValueError("invalid inventory")
        rows.extend(batch)
        nxt=result.get("nextPageToken")
        if not nxt:
            return rows
        if nxt==token:
            break
        token=nxt
    raise ValueError("inventory incomplete")

KNOWN_TAGS = ("production", "production-candidate", "development", "qa")

def collect(client):
    # Fixed region, bounded inventory. No raw AWS payload or IP/ARN leaves Lambda.
    rows=pages(client,"get_instances","instances")
    ips=pages(client,"get_static_ips","staticIps")
    snaps=pages(client,"get_instance_snapshots","instanceSnapshots")
    captured=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    selected={}
    for key,label,desired,aliases,url in ENVIRONMENTS:
        matches=[x for x in rows if x.get("name") in aliases] if aliases else []
        item={"environment":key,"label":label,"desired":desired,"url":url,
              "provisioned":bool(aliases),"observed_at":captured if aliases else None,
              "reason":environment_state(key)["reason"],
              "actual":None,"tag":None,
              "state":"not-provisioned" if not aliases else "unknown",
              "availability":"not-provisioned" if not aliases else "unknown",
              "static":None,"snapshots":None}
        if len(matches)==1:
            row=matches[0]
            tags={x.get("key"):x.get("value") for x in row.get("tags",[])}
            if str(tags.get("Project","")).lower()=="bakata" and row.get("location",{}).get("regionName")==REGION:
                state=row.get("state",{}).get("name")
                tag=tags.get("Environment")
                item.update(actual=row["name"],tag=tag if tag in KNOWN_TAGS else "unknown",
                            state=state if state in ("running","stopped","pending","stopping") else "unknown",
                            static=row.get("isStaticIp") is True,
                            snapshots=sum(x.get("fromInstanceName")==row["name"] and x.get("state")=="available" for x in snaps))
        selected[key]=item
    network=network_summary(selected,ips)
    for key,item in selected.items():
        item["network"]=network[key]["state"]
    return {"captured":captured,"instance_count":len(rows),
            "environments":list(selected.values()),
            "scope":"aws-inventory-only","deploy_enabled":False}


def decorate_environments(environments, p0):
    """Derive availability from fresh host evidence; never from a name alone."""
    host = (p0 or {}).get("production") if (p0 or {}).get("state") == "fresh" else None
    for item in environments or []:
        if not item.get("provisioned"):
            item["availability"]="not-provisioned"
            item["observed_at"]=None
            item.pop("host_observed_at",None)
            continue
        if item.get("state") in ("stopped", "stopping"):
            item["availability"]="stopped"
            continue
        if item.get("environment") != "production":
            # P0 host evidence describes production only; never bind it to
            # QA (or any other environment) by proximity.
            item["availability"]="unknown"
            item.pop("host_observed_at",None)
            continue
        if item.get("state") != "running" or host is None:
            item["availability"]="unknown"
            continue
        values=[host.get(key) for key in ("wordpress","database","storefront","woo_store_api")]
        if any(value == "unhealthy" for value in values):
            item["availability"]="degraded"
        elif all(value == "healthy" for value in values):
            item["availability"]="available"
        else:
            item["availability"]="unknown"
        # Only claim a host observation when host evidence actually contributed
        # data; a fresh P0 envelope can still carry stale/absent host facts.
        if host.get("commit") or host.get("resources"):
            item["host_observed_at"]=((host.get("resources") or {}).get("captured")
                                      or host.get("observed_at"))
        item["hostname"]=host.get("hostname")
        item["node_id"]=host.get("node_id")
    return environments


# One fixed, private, versioned evidence object; no host execution or GitHub secrets.
P0_KEY = "observability/p0/current.json"
P0_WORKFLOWS = ("foundation", "portal", "preflight")
P0_STATES = ("healthy", "unhealthy", "unknown")
P0_MAX_BYTES = 16384

def resource_evidence(value, captured, now):
    # Optional extension: old producers and invalid samples must not break P0.
    try:
        if type(value) is not dict:
            return None
        stamp=dt.datetime.fromisoformat(value["captured"])
        if stamp.tzinfo is None or not -30<=(captured-stamp).total_seconds()<=180 or not -30<=(now-stamp).total_seconds()<=300:
            return None
        limits={"cpu_pct":100,"memory_pct":100,"root_disk_pct":100,"uptime_seconds":3153600000}
        valid={k:value[k] for k,limit in limits.items() if type(value.get(k)) is int and 0<=value[k]<=limit}
        return dict(valid,captured=stamp.isoformat()) if valid else None
    except (KeyError,ValueError,TypeError,OverflowError):
        return None

P0_CONTAINER_ROLES = ("wordpress", "mariadb", "proxy")
P0_CONTAINER_STATUSES = ("running", "paused", "restarting", "exited", "dead", "created")

def _p0_containers(value):
    if type(value) is not dict:
        return None
    out = {}
    for role in P0_CONTAINER_ROLES:
        row = value.get(role)
        if type(row) is not dict:
            out[role] = {"name": None, "status": "unknown"}
            continue
        name = row.get("name")
        if name == "unknown" or not (isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}", name)):
            name = None
        status = row.get("status") if row.get("status") in P0_CONTAINER_STATUSES else "unknown"
        out[role] = {"name": name, "status": status}
    return out

def _evidence_absent(exc):
    """True only for a definitive absent object (NoSuchKey/404)."""
    response = getattr(exc, "response", None)
    if type(response) is dict:
        error = response.get("Error")
        code = error.get("Code") if type(error) is dict else None
        if code in ("NoSuchKey", "404", "NotFound"):
            return True
        meta = response.get("ResponseMetadata")
        if type(meta) is dict and meta.get("HTTPStatusCode") == 404:
            return True
    if getattr(exc, "code", None) == 404:
        return True
    return str(exc).strip() in ("NoSuchKey", "404", "NotFound")

def catalog_evidence(value,captured,now):
    """Optional aggregate only; catalog presence does not verify provider coverage."""
    try:
        if type(value) is not dict or any(value.get(k)!=v for k,v in (
            ("source","wp-visible-catalog"),("scope","production"),("mode","observed-visible"))):
            return None
        stamp=dt.datetime.fromisoformat(value["captured"])
        if stamp.tzinfo is None or not -30<=(captured-stamp).total_seconds()<=180 or not -30<=(now-stamp).total_seconds()<=300:
            return None
        products,observations=value["products"],value["observations"]
        if type(products) is not int or type(observations) is not int or not 0<=products<=observations<=10**9 or bool(products)!=bool(observations):
            return None
        latest=None
        if observations:
            latest=dt.datetime.fromisoformat(value["latest_observation"])
            if latest.tzinfo is None or latest>stamp+dt.timedelta(seconds=30):
                return None
        elif value["latest_observation"] is not None:
            return None
        return {"source":"wp-visible-catalog","scope":"production","mode":"observed-visible",
                "captured":stamp.isoformat(),"products":products,"observations":observations,
                "latest_observation":latest.isoformat() if latest else None}
    except (KeyError,ValueError,TypeError,OverflowError):
        return None

def devops_stamp(value, captured):
    try:
        stamp=dt.datetime.fromisoformat(value)
        if stamp.tzinfo is not None and stamp<=captured+dt.timedelta(seconds=30):
            return stamp
    except (TypeError,ValueError,OverflowError):
        pass
    return None

def workflow_detail(row,captured):
    detail={}
    for key in ("created_at","run_started_at","updated_at"):
        stamp=devops_stamp(row.get(key),captured)
        if stamp is not None: detail[key]=stamp.isoformat()
    event=row.get("event")
    if event in ("push","pull_request","workflow_dispatch","schedule","workflow_run","merge_group"):
        detail["event"]=event
    attempt=row.get("run_attempt")
    if type(attempt) is int and 1<=attempt<=1000: detail["run_attempt"]=attempt
    return detail

def workflow_history(rows, workflow, captured):
    import re
    if type(rows) is not list or not 1<=len(rows)<=5: return []
    result=[]
    seen=set()
    for r in rows:
        if type(r) is not dict or r.get("workflow")!=workflow: return []
        run=r.get("run_id")
        sha=r.get("head_sha")
        state=r.get("status")
        conclusion=r.get("conclusion")
        if (type(run) is not int or not 0<run<10**18 or run in seen or not isinstance(sha,str)
            or not re.fullmatch(r"[a-f0-9]{40}",sha)
            or state not in ("queued","in_progress","completed","waiting","pending","requested")
            or conclusion not in (None,"success","failure","cancelled","skipped","timed_out","action_required","neutral","stale","startup_failure")): return []
        seen.add(run)
        item={k:r[k] for k in ("workflow","run_id","head_sha","status","conclusion")}
        item.update(workflow_detail(r,captured))
        result.append(item)
    return result

def p0_evidence(value, now):
    """Return only typed, allowlisted evidence. Never trust labels or URLs in S3."""
    import re
    unknown = {"state":"unknown","captured":None,"production":None,"workflows":[]}
    try:
        if type(value) is not dict or value.get("schema") != "bakata-control-p0-v1":
            return unknown
        captured = dt.datetime.fromisoformat(value["captured"])
        if captured.tzinfo is None:
            return unknown
        age = (now-captured).total_seconds()
        if age < -30 or age > 86400:
            return unknown
        host = value["production"]
        if type(host) is not dict:
            return unknown
        commit = host.get("commit")
        # Mounted-pointer is the only commit basis: host_observer never
        # emits tracked=clean (no mounted git checkout exists there), so
        # the former tracked/mounted-checkout path was dead. See Fase 4.
        verified = (isinstance(commit,str) and re.fullmatch(r"[a-f0-9]{40}",commit)
                    and host.get("mounts") == "verified"
                    and host.get("release_marker") == "clear"
                    and host.get("pointer") == "verified")
        health = {k:host.get(k) if host.get(k) in P0_STATES else "unknown"
                  for k in ("wordpress","database","storefront","woo_store_api")}
        health["release_marker"] = host.get("release_marker") if host.get("release_marker") in ("clear","present") else "unknown"
        health["commit"] = commit if verified else None
        health["commit_basis"] = "mounted-pointer" if verified else "unknown"
        # Inner host capture time wins over the envelope time when present
        # and coherent with it; never invent a fresher observation.
        inner_stamp = None
        for key in ("host_captured", "observed_at", "captured"):
            raw_stamp = host.get(key)
            if not isinstance(raw_stamp, str):
                continue
            try:
                candidate = dt.datetime.fromisoformat(raw_stamp)
            except ValueError:
                continue
            if candidate.tzinfo is None:
                continue
            if -30 <= (captured - candidate).total_seconds() <= 300:
                inner_stamp = candidate
                break
        health["observed_at"] = (inner_stamp or captured).isoformat()
        health["host_captured"] = inner_stamp.isoformat() if inner_stamp else None
        hostname = host.get("hostname")
        health["hostname"] = hostname if isinstance(hostname,str) and re.fullmatch(r"ip-[0-9]{1,3}-[0-9]{1,3}-[0-9]{1,3}-[0-9]{1,3}",hostname) else None
        node_id = host.get("node_id") or host.get("managed_node")
        health["node_id"] = node_id if isinstance(node_id,str) and re.fullmatch(r"mi-[0-9a-f]{17}",node_id) else None
        health["containers"] = _p0_containers(host.get("containers"))
        health["resources"]=resource_evidence(host.get("resources"),captured,now)
        health["catalog"]=catalog_evidence(host.get("catalog"),captured,now) if verified else None
        # Workflow isolation: one malformed row degrades only the workflow
        # list to [], never the whole P0 production evidence to unknown.
        workflows = []
        rows = value.get("workflows")
        if type(rows) is list and len(rows) <= len(P0_WORKFLOWS):
            seen = set()
            parsed = []
            valid = True
            for row in rows:
                if type(row) is not dict or row.get("workflow") not in P0_WORKFLOWS or row["workflow"] in seen:
                    valid = False; break
                seen.add(row["workflow"])
                run = row.get("run_id")
                sha = row.get("head_sha")
                state = row.get("status")
                conclusion = row.get("conclusion")
                if (type(run) is not int or not 0 < run < 10**18 or not isinstance(sha,str)
                    or not re.fullmatch(r"[a-f0-9]{40}",sha) or state not in ("queued","in_progress","completed","waiting","pending","requested")
                    or conclusion not in (None,"success","failure","cancelled","skipped","timed_out","action_required","neutral","stale","startup_failure")):
                    valid = False; break
                item={"workflow":row["workflow"],"run_id":run,"head_sha":sha,
                      "status":state,"conclusion":conclusion}
                item.update(workflow_detail(row,captured))
                history=workflow_history(row.get("history"),row["workflow"],captured)
                if history and all(history[0][k]==item[k] for k in ("run_id","head_sha","status","conclusion")):
                    item["history"]=history
                parsed.append(item)
            if valid:
                workflows = parsed
        return {"state":"fresh" if age <= 300 else "stale","captured":captured.isoformat(),
                "production":health,"workflows":workflows}
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        return unknown

def read_p0(client, bucket, now):
    unknown = p0_evidence(None,now)
    if not bucket:
        return unknown
    try:
        obj=client.get_object(Bucket=bucket,Key=P0_KEY,ExpectedBucketOwner=os.environ["AWS_ACCOUNT_ID"])
        stream=obj["Body"]
        try:
            if not 0 < obj.get("ContentLength",0) <= P0_MAX_BYTES:
                return unknown
            raw=stream.read(P0_MAX_BYTES+1)
            if len(raw)>P0_MAX_BYTES:
                return unknown
            return p0_evidence(json.loads(raw),now)
        finally:
            stream.close()
    except Exception as exc:
        if _evidence_absent(exc):
            return {"state":"missing","captured":None,"production":None,"workflows":[]}
        return unknown


P1_KEY = "observability/p1/current.json"
P1_SERVICES = ("lightsail","route53","ssm","bedrock","secrets","cost_explorer","s3","lambda","other")

def daily_cost_evidence(c,start,end):
    rows=c.get("daily")
    if type(rows) is not list or len(rows)!=(end-start).days or not 1<=len(rows)<=31:
        return None
    out=[]
    for i,row in enumerate(rows):
        expected=(start+dt.timedelta(days=i)).isoformat()
        if (type(row) is not dict or row.get("date")!=expected
            or type(row.get("estimated")) is not bool or type(row.get("usd_micros")) is not int
            or abs(row["usd_micros"])>10**14):
            return None
        out.append({k:row[k] for k in ("date","usd_micros","estimated")})
    if sum(r["usd_micros"] for r in out)!=c["usd_micros"] or any(r["estimated"] for r in out)!=c["estimated"]:
        return None
    return out

def repository_evidence(value,captured,now):
    import re
    if type(value) is not dict: return None
    stamp=devops_stamp(value.get("captured"),captured)
    if stamp is None or not -30<=(now-stamp).total_seconds()<=3600: return None
    result={"captured":stamp.isoformat(),"pulls":None,"release":None,"main":None,"census_artifact":None,"store_artifacts":None}
    rows=value.get("store_artifacts")
    if type(rows) is list and len(rows)<=10:
        clean=[]; seen=set()
        for row in rows:
            if (type(row) is not dict or not all(type(row.get(k)) is int and 0<row[k]<10**16 for k in ("run_id","attempt"))
                or row["run_id"] in seen or not all(isinstance(row.get(k),str) and re.fullmatch("[a-f0-9]{40}",row[k]) for k in ("sha","builder_sha"))
                or row.get("publisher_state") not in ("success","failure","cancelled","timed_out","pending","unknown")
                or row.get("artifact_state") not in ("listed","missing","expired","unknown")
                or (row["publisher_state"]!="success" and row["artifact_state"]!="unknown")): break
            item={k:row[k] for k in ("sha","builder_sha","run_id","attempt","publisher_state","artifact_state")}
            item.update(scope="inventory-only",artifact_id=None,github_digest=None,expires_at=None)
            if row["artifact_state"]=="listed":
                try: expiry=dt.datetime.fromisoformat(row["expires_at"])
                except (KeyError,TypeError,ValueError,OverflowError): break
                if (expiry.tzinfo is None or type(row.get("artifact_id")) is not int or not 0<row["artifact_id"]<10**16
                    or not isinstance(row.get("github_digest"),str) or not re.fullmatch("sha256:[a-f0-9]{64}",row["github_digest"])): break
                if expiry<=now: item["artifact_state"]="expired"
                else: item.update(artifact_id=row["artifact_id"],github_digest=row["github_digest"],expires_at=expiry.isoformat())
            elif any(row.get(k) is not None for k in ("artifact_id","github_digest","expires_at")): break
            seen.add(row["run_id"]); clean.append(item)
        else: result["store_artifacts"]=clean
    a=value.get("census_artifact")
    if (type(a) is dict and all(type(a.get(k)) is int and 0<a[k]<10**16 for k in ("run_id","attempt"))
        and isinstance(a.get("sha"),str) and re.fullmatch(r"[a-f0-9]{40}",a["sha"])
        and a.get("ci_state") in ("success","failure","cancelled","timed_out","pending","unknown")
        and a.get("artifact_state") in ("listed","missing","expired","unknown")
        and (a["artifact_state"]=="unknown" or a["ci_state"]=="success")
        and ((a["artifact_state"]=="listed" and type(a.get("artifact_id")) is int and 0<a["artifact_id"]<10**16)
             or (a["artifact_state"]!="listed" and a.get("artifact_id") is None))):
        result["census_artifact"]={k:a[k] for k in ("run_id","attempt","sha","ci_state","artifact_state","artifact_id")}
        result["census_artifact"]["scope"]="inventory-only"
    main=value.get("main")
    if type(main) is dict and isinstance(main.get("sha"),str) and re.fullmatch(r"[a-f0-9]{40}",main["sha"]):
        result["main"]={"sha":main["sha"]}
    release=value.get("release")
    if type(release) is dict and type(release.get("id")) is int and 0<release["id"]<10**18:
        tag=release.get("tag")
        published=devops_stamp(release.get("published_at"),stamp)
        if isinstance(tag,str) and re.fullmatch(r"[A-Za-z0-9._/+-]{1,100}",tag) and published:
            result["release"]={"id":release["id"],"tag":tag,"published_at":published.isoformat()}
    pulls=value.get("pulls")
    if type(pulls) is list and len(pulls)<=20:
        seen=set()
        clean=[]
        for r in pulls:
            if type(r) is not dict: break
            number=r.get("number")
            base=r.get("base")
            updated=devops_stamp(r.get("updated_at"),stamp)
            if (type(number) is not int or not 0<number<10**9 or number in seen or type(r.get("draft")) is not bool
                or not isinstance(base,str) or not re.fullmatch(r"[A-Za-z0-9._/+-]{1,120}",base) or not updated): break
            seen.add(number)
            clean.append({"number":number,"draft":r["draft"],"base":base,"updated_at":updated.isoformat()})
        else: result["pulls"]=clean
    return result

_BACKUP_AVAILABILITY = ("listed", "unknown")
_BACKUP_INTEGRITY = ("verified", "unknown")
_BACKUP_FRESHNESS = ("fresh", "stale", "unknown")
_BACKUP_RESTORE = ("verified-disposable", "unknown")
_BACKUP_VERIFICATION_KEYS = frozenset(("availability", "integrity", "freshness", "restore",
                                       "captured", "source_commit", "restore_tables", "restore_files"))

def _backup_verification(value, expected):
    """Collector parser output for one group; strict coherence or absent.

    Only sanitized combine() enums ever replace the not-verified defaults.
    A verification whose captured stamp does not match the inventory stamp
    it claims to describe, or with incoherent fields, is rejected whole
    (fail-closed); free-form producer integrity/restore strings are ignored.
    """
    if type(value) is not dict or set(value) - _BACKUP_VERIFICATION_KEYS or expected is None:
        return None
    if (value.get("availability") not in _BACKUP_AVAILABILITY
            or value.get("integrity") not in _BACKUP_INTEGRITY
            or value.get("freshness") not in _BACKUP_FRESHNESS
            or value.get("restore") not in _BACKUP_RESTORE):
        return None
    captured, commit = value.get("captured"), value.get("source_commit")
    tables, files = value.get("restore_tables"), value.get("restore_files")
    if value["availability"] == "unknown":
        if (value["integrity"] != "unknown" or value["freshness"] != "unknown"
                or captured is not None or commit is not None):
            return None
    else:
        if value["freshness"] == "unknown" or captured is None:
            return None
        try:
            stamp = dt.datetime.fromisoformat(str(captured).replace("Z", "+00:00"))
        except (TypeError, ValueError, OverflowError):
            return None
        if stamp.tzinfo is None or stamp != expected:
            return None
        captured = stamp.isoformat()
    if commit is not None and not (isinstance(commit, str) and re.fullmatch(r"[a-f0-9]{40}", commit)):
        return None
    if tables is None and files is None:
        if value["restore"] == "verified-disposable":
            return None
    elif not (type(tables) is int and 0 < tables <= 10000
              and type(files) is int and 0 < files <= 10 ** 7):
        return None
    return {"availability": value["availability"], "integrity": value["integrity"],
            "freshness": value["freshness"], "restore": value["restore"],
            "captured": captured, "source_commit": commit,
            "restore_tables": tables, "restore_files": files}

def p1_evidence(value, now):
    """Sanitized planning data only. A manifest pass never authorizes a deploy."""
    import re
    unknown={"state":"unknown","captured":None,"backup":None,"costs":None,
             "release":{"decision":"blocked"}}
    try:
        if type(value) is not dict or value.get("schema")!="bakata-control-p1-v1":
            return unknown
        captured=dt.datetime.fromisoformat(value["captured"])
        if captured.tzinfo is None:
            return unknown
        age=(now-captured).total_seconds()
        if age < -30 or age > 86400:
            return unknown
        backup=None
        b=value.get("backup")
        if type(b) is dict and b.get("state") in ("inventory-complete","incomplete","missing"):
            def _backup_source(candidate):
                source=b.get("source")
                if (type(source) is dict and isinstance(source.get("bucket"),str)
                        and re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]",source["bucket"])):
                    candidate["source"]={"bucket":source["bucket"],
                                      "prefix": source.get("prefix") if isinstance(source.get("prefix"),str) and re.fullmatch(r"[A-Za-z0-9/_-]{0,80}",source["prefix"]) else None}
                # The 4 GB off-host contract has exactly four known objects;
                # a producer-supplied lower count cannot redefine it.
                if (candidate.get("source") or {}).get("prefix")=="prod4gb/" and candidate["expected"]!=4:
                    return None
                return candidate
            if b["state"]=="missing":
                # Zero backup groups is a definitive inventory result, not
                # "unknown" and not "incomplete": accept the minimal shape.
                expected=b.get("expected",4)
                if (type(b.get("count")) is int and b["count"]==0
                        and b.get("files",0)==0 and b.get("bytes",0)==0
                        and b.get("latest") is None and b.get("latest_attempt") is None
                        and b.get("latest_complete") is None
                        and type(expected) is int and 1<=expected<=6):
                    backup=_backup_source({"state":"missing","count":0,"latest":None,
                                           "latest_attempt":None,"latest_complete":None,
                                           "files":0,"bytes":0,"expected":expected,
                                           "integrity":"not-verified","restore":"not-verified",
                                           "availability":"not-verified","source_commit":None,
                                           "verification":None,"latest_attempt_verification":None,
                                           "freshness":"missing"})
            else:
                stamp=dt.datetime.fromisoformat(b.get("latest_attempt") or b["latest"])
                expected=b.get("expected",6)
                complete_stamp=None; complete_ok=True
                if "latest_complete" in b:
                    if b["latest_complete"] is None:
                        complete_stamp=None
                    else:
                        try:
                            complete_stamp=dt.datetime.fromisoformat(b["latest_complete"])
                        except (TypeError,ValueError,OverflowError):
                            complete_ok=False
                elif b["state"]=="inventory-complete":
                    complete_stamp=stamp
                if (complete_ok and stamp.tzinfo is not None and stamp<=captured
                    and (complete_stamp is None or (complete_stamp.tzinfo is not None
                         and complete_stamp<=stamp and complete_stamp<=captured))
                    and all(type(b.get(k)) is int and 0<=b[k]<=10**14 for k in ("count","files","bytes"))
                    and type(expected) is int and 1<=expected<=6 and b["files"]<=expected
                    and b["count"]>0
                    and (b["state"]!="inventory-complete" or (b["files"]==expected and b["bytes"]>0))):
                    # Parser output replaces the not-verified defaults only
                    # when it coherently describes the complete copy (and,
                    # separately, the latest attempt when it differs).
                    verification=_backup_verification(b.get("verification"),complete_stamp) if complete_stamp is not None else None
                    attempt_verification=_backup_verification(b.get("latest_attempt_verification"),stamp) if stamp!=complete_stamp else None
                    backup={"state":b["state"],"count":b["count"],"latest":stamp.isoformat(),
                            "latest_attempt":stamp.isoformat(),
                            "latest_complete":complete_stamp.isoformat() if complete_stamp else None,
                            "files":b["files"],"bytes":b["bytes"],"expected":expected,
                            "integrity":verification["integrity"] if verification else "not-verified",
                            "restore":verification["restore"] if verification else "not-verified",
                            "availability":verification["availability"] if verification else "not-verified",
                            "source_commit":verification["source_commit"] if verification else None,
                            "verification":verification,
                            "latest_attempt_verification":attempt_verification}
                    # Freshness follows the latest *complete* copy, not a
                    # merely recent incomplete attempt.
                    if verification is not None:
                        backup["freshness"]=verification["freshness"]
                    elif complete_stamp is not None:
                        backup_age=(now-complete_stamp).total_seconds()
                        backup["freshness"]="fresh" if 0<=backup_age<=86400 else "stale"
                    else:
                        backup["freshness"]="stale"
                    backup=_backup_source(backup)
        costs=None
        c=value.get("costs")
        if type(c) is dict and c.get("scope")=="account" and c.get("metric")=="UnblendedCost":
            start=dt.date.fromisoformat(c["start"])
            end=dt.date.fromisoformat(c["end_exclusive"])
            rows=c["services"]
            if (start==end.replace(day=1) and start<end<=captured.date()
                and type(c.get("estimated")) is bool and type(rows) is list and 0<len(rows)<=len(P1_SERVICES)
                and all(type(r) is dict and r.get("service") in P1_SERVICES and type(r.get("usd_micros")) is int and abs(r["usd_micros"])<=10**14 for r in rows)
                and len({r["service"] for r in rows})==len(rows)
                and type(c.get("usd_micros")) is int and abs(c["usd_micros"])<=10**14
                and c["usd_micros"]==sum(r["usd_micros"] for r in rows)):
                costs={k:c[k] for k in ("start","end_exclusive","estimated","scope","metric","usd_micros")}
                costs["services"]=[{"service":r["service"],"usd_micros":r["usd_micros"]} for r in rows]
                try:
                    billing=dt.datetime.fromisoformat(c["billing_captured"])
                    if billing.tzinfo is not None and end<=billing.date() and 0<=(captured-billing).total_seconds()<=108000 and 0<=(now-billing).total_seconds()<=108000:
                        costs["billing_captured"]=billing.isoformat()
                        daily=daily_cost_evidence(c,start,end)
                        if daily is not None: costs["daily"]=daily
                    else:
                        costs=None
                except (KeyError,ValueError,TypeError,OverflowError):
                    if "billing_captured" in c: costs=None
        release={"decision":"blocked"}
        r=value.get("release")
        if type(r) is dict and r.get("decision")=="review-required" and r.get("reason")=="manifest-only":
            if isinstance(r.get("commit"),str) and re.fullmatch(r"[a-f0-9]{40}",r["commit"]) and isinstance(r.get("manifest_sha256"),str) and re.fullmatch(r"[a-f0-9]{64}",r["manifest_sha256"]):
                release={"decision":"review-required","commit":r["commit"],"manifest_sha256":r["manifest_sha256"]}
        return {"state":"fresh" if age<=3600 else "stale","captured":captured.isoformat(),
                "backup":backup,"costs":costs,"release":release,"repository":repository_evidence(value.get("repository"),captured,now)}
    except (KeyError,ValueError,TypeError,AttributeError,OverflowError):
        return unknown

def read_p1(client,bucket,now):
    unknown=p1_evidence(None,now)
    if not bucket:
        return unknown
    try:
        obj=client.get_object(Bucket=bucket,Key=P1_KEY,ExpectedBucketOwner=os.environ["AWS_ACCOUNT_ID"])
        stream=obj["Body"]
        try:
            if not 0<obj.get("ContentLength",0)<=P0_MAX_BYTES:
                return unknown
            raw=stream.read(P0_MAX_BYTES+1)
            return p1_evidence(json.loads(raw),now) if len(raw)<=P0_MAX_BYTES else unknown
        finally:
            stream.close()
    except Exception as exc:
        if _evidence_absent(exc):
            return {"state":"missing","captured":None,"backup":None,"costs":None,
                    "release":{"decision":"blocked"}}
        return unknown


P2_KEY="observability/p2/current.json"
BAB_KEY="observability/bab/current.json"
P2_ALARMS=("blocked-agents","runtime-errors","dropped-invocations","schedule-target-errors")
P2_EXECUTIONS=("RUNNING","SUCCEEDED","FAILED","TIMED_OUT","ABORTED","PENDING_REDRIVE")

def p2_evidence(value,now):
    """QA infrastructure evidence only; never an agent or spend authorization."""
    unknown={"state":"unknown","captured":None,"agents":None}
    try:
        if type(value) is not dict or value.get("schema")!="bakata-control-p2-v1":
            return unknown
        captured=dt.datetime.fromisoformat(value["captured"])
        if captured.tzinfo is None:
            return unknown
        age=(now-captured).total_seconds()
        if age < -30 or age > 86400:
            return unknown
        a=value.get("agents")
        if type(a) is not dict or a.get("scope")!="qa":
            return unknown
        schedule=a.get("schedule")
        schedule=schedule if schedule in ("ENABLED","DISABLED") else "unknown"
        alarms=a.get("alarms")
        alarms={k:alarms[k] for k in P2_ALARMS if type(alarms) is dict and alarms.get(k) in ("OK","ALARM","INSUFFICIENT_DATA")}
        executions=None
        x=a.get("executions")
        if type(x) is dict:
            n=x.get("sample_count")
            counts=x.get("counts")
            latest=x.get("latest_start")
            if (type(n) is int and 0<=n<=10 and type(counts) is dict and set(counts)==set(P2_EXECUTIONS)
                and all(type(v) is int and 0<=v<=10 for v in counts.values()) and sum(counts.values())==n):
                if n==0 and latest is None:
                    executions={"sample_count":n,"counts":counts,"latest_start":None}
                elif n>0 and isinstance(latest,str):
                    stamp=dt.datetime.fromisoformat(latest)
                    if stamp.tzinfo is not None and stamp<=now:
                        executions={"sample_count":n,"counts":counts,"latest_start":stamp.isoformat()}
        return {"state":"fresh" if age<=300 else "stale","captured":captured.isoformat(),
                "agents":{"scope":"qa","schedule":schedule,"executions":executions,"alarms":alarms}}
    except (KeyError,ValueError,TypeError,AttributeError,OverflowError):
        return unknown

def read_p2(client,bucket,now):
    unknown=p2_evidence(None,now)
    if not bucket:
        return unknown
    try:
        obj=client.get_object(Bucket=bucket,Key=P2_KEY,ExpectedBucketOwner=os.environ["AWS_ACCOUNT_ID"])
        stream=obj["Body"]
        try:
            if not 0<obj.get("ContentLength",0)<=P0_MAX_BYTES:
                return unknown
            raw=stream.read(P0_MAX_BYTES+1)
            return p2_evidence(json.loads(raw),now) if len(raw)<=P0_MAX_BYTES else unknown
        finally:
            stream.close()
    except Exception as exc:
        if _evidence_absent(exc):
            return {"state":"missing","captured":None,"agents":None}
        return unknown

def github_fetch(path, method="GET", body=None, authorization=None):
    """Fixed api.github.com origin, bounded response, backend-only credential."""
    import urllib.request
    if not isinstance(path, str) or not path or any(x in path for x in ("://", "\n", "\r")):
        raise ValueError("invalid-github-path")
    # The GitHub compare API intentionally uses three dots. Admit only the
    # exact immutable-SHA-to-main comparison, never arbitrary traversal.
    comparison = re.fullmatch(r"compare/[0-9a-f]{40}\.\.\.main", path)
    if (".." in path or path.startswith("compare/")) and not comparison:
        raise ValueError("invalid-github-path")
    if comparison:
        if method != "GET" or body is not None:
            raise ValueError("invalid-github-method")
        if not isinstance(authorization, str) or not authorization:
            raise ValueError("github-source-auth-required")
    elif path.startswith("contents/"):
        # Only the two CI source files, at a full immutable SHA. No generic
        # file browser, caller-selected repository, anonymous fallback or write.
        if not re.fullmatch(
            r"contents/(?:\.github/workflows/ci\.yml|docs/ci/required-step-manifest\.json)\?ref=[0-9a-f]{40}", path
        ):
            raise ValueError("invalid-github-path")
        if method != "GET" or body is not None:
            raise ValueError("invalid-github-method")
        if not isinstance(authorization, str) or not authorization:
            raise ValueError("github-source-auth-required")
    elif not path.startswith(("commits?", "actions/", "deployments", "app/installations/")):
        raise ValueError("invalid-github-path")
    if method not in ("GET", "POST"):
        raise ValueError("invalid-github-method")
    url = "https://api.github.com/repos/" + release_center.REPO + "/" + path
    if path.startswith("app/installations/"):
        url = "https://api.github.com/" + path
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "bakata-control-portal"})
    if authorization is not None:
        if not isinstance(authorization, str) or not authorization:
            raise ValueError("invalid-github-authorization")
        request.add_header("Authorization", "Bearer " + authorization)
    with urllib.request.urlopen(request, timeout=8) as stream:  # no redirects to other origins
        raw = stream.read(GITHUB_MAX_BYTES + 1)
    if len(raw) > GITHUB_MAX_BYTES:
        raise ValueError("github-response-too-large")
    return json.loads(raw)


def github_auth(now):
    """Return (installation token or None, mode).

    Modes are explicit: ``app`` (validated temporary token), ``public``
    (no App configured, anonymous reads only) and ``failed`` (App configured
    but authentication failed; callers must not present public data as
    authenticated). GITHUB_AUTH_REASON carries a fixed, non-secret code.
    """
    global GITHUB_AUTH_REASON, GITHUB_APP_PERMISSIONS
    GITHUB_AUTH_REASON = None
    GITHUB_APP_PERMISSIONS = []
    arn = os.environ.get("GITHUB_APP_SECRET_ARN")
    if not arn:
        return None, "public"
    if arn != github_app.SECRET_ARN:
        GITHUB_AUTH_REASON = "secret-arn-mismatch"
        GITHUB_TOKEN_CACHE.clear()
        return None, "failed"
    try:
        import boto3
        secret = boto3.client("secretsmanager", region_name=REGION).get_secret_value(
            SecretId=arn)["SecretString"]
    except Exception:
        GITHUB_AUTH_REASON = "secret-read-failed"
        GITHUB_TOKEN_CACHE.clear()
        return None, "failed"
    try:
        result = github_app.installation_token(
            github_fetch, app_id=os.environ["GITHUB_APP_ID"],
            installation_id=int(os.environ["GITHUB_INSTALLATION_ID"]), pem=secret,
            now=int(now.timestamp()), cache=GITHUB_TOKEN_CACHE)
        GITHUB_APP_PERMISSIONS = list(result.get("permissions") or [])
        return result["token"], "app"
    except ValueError as exc:
        code = str(exc)
        GITHUB_AUTH_REASON = code if code in GITHUB_AUTH_REASONS else "token-validation-failed"
    except Exception as exc:
        import urllib.error
        GITHUB_AUTH_REASON = ("token-request-http-" + str(exc.code)
                              if isinstance(exc, urllib.error.HTTPError) else "token-request-failed")
    # Never log the PEM, token or exception text.
    GITHUB_TOKEN_CACHE.clear()
    return None, "failed"


def _cache_read(cache_path, now):
    try:
        data = json.loads(Path(cache_path).read_text(encoding="utf-8"))
        if (type(data) is dict and type(data.get("fetched")) is int
                and 0 <= now - data["fetched"] <= GITHUB_TTL_SECONDS
                and type(data.get("pages")) is dict):
            return data["pages"]
    except (OSError, ValueError, TypeError):
        pass
    return None


def _cache_write(cache_path, now, pages):
    try:
        Path(cache_path).write_text(json.dumps({"fetched": now, "pages": pages},
                                               sort_keys=True, separators=(",", ":")), encoding="utf-8")
    except OSError:
        pass


def installed_release(p0, environments):
    """Release actually mounted on each host, kept apart from GitHub records."""
    p0 = p0 if type(p0) is dict else {}
    host = p0.get("production") if type(p0.get("production")) is dict else {}
    production = {"target": "production", "sha": None, "state": "unknown",
                  "source": "host-evidence", "observed_at": None}
    if (p0.get("state") == "fresh" and host.get("commit_basis") == "mounted-pointer"
            and isinstance(host.get("commit"), str) and re.fullmatch(r"[a-f0-9]{40}", host["commit"])):
        production.update(sha=host["commit"], state="observed",
                          observed_at=host.get("observed_at") or p0.get("captured"))
    elif p0.get("state") != "fresh" and p0.get("captured"):
        production.update(state="stale", observed_at=p0.get("captured"))
    qa_row = next((row for row in environments or [] if row.get("environment") == "qa"), {})
    qa = {"target": "qa", "sha": None,
          "state": "not-provisioned" if not qa_row.get("provisioned") else "unknown",
          "source": None, "observed_at": qa_row.get("observed_at")}
    return {"production": production, "qa": qa}


def _installed_fingerprint(installed):
    # Identity of the cached installed rows that matter for the delta: a new
    # installation (different SHA/state) must not wait out the GitHub TTL.
    if type(installed) is not dict:
        return None
    rows = []
    for target in sorted(installed):
        row = installed.get(target)
        if type(row) is dict:
            rows.append((target, row.get("sha"), row.get("state"), row.get("observed_at")))
    return tuple(rows)


def release_center_evidence(fetch=None, now=None, page=1, artifacts=None,
                            installed=None, cache_path=GITHUB_CACHE, cache=True):
    """Sanitized GitHub inventory for the Despliegues view; cached for ten minutes.

    Read-only: no dispatch, no artifact download, no token in the payload.
    """
    now_dt = now or dt.datetime.now(dt.timezone.utc)
    stamp = int(now_dt.timestamp())
    if type(page) is not int or not 1 <= page <= 20:
        raise ValueError("invalid-page")
    pages = _cache_read(cache_path, stamp) if cache else None
    if pages and str(page) in pages:
        cached = pages[str(page)]
        # The cache key is only the page; installed rows are baked into the
        # cached overview (including release_delta), so refresh on change.
        if (_installed_fingerprint(installed) is None or type(cached) is not dict
                or _installed_fingerprint(cached.get("installed"))
                == _installed_fingerprint(installed)):
            return cached
    if fetch is None:
        authorization, auth = github_auth(now_dt)
        if auth == "failed":
            return {"state": "unavailable", "reason": "github-auth-failed",
                    "auth": "failed", "auth_error": GITHUB_AUTH_REASON}
        fetch = lambda path, method="GET", body=None: github_fetch(path, method, body, authorization)
    else:
        auth = "injected"
    deployed = {}
    for target in release_center.TARGETS:
        try:
            deployed[target] = release_center.deployed(fetch, target)
        except (RuntimeError, ValueError, OSError, KeyError, TypeError):
            deployed[target] = {"target": target, "deployment_id": None, "sha": None,
                                "state": "unknown", "created_at": None}
    # Reuse the cached page-1 head for later pages so main_sha stays the
    # actual main head without an extra GitHub call; release_overview
    # falls back to one bounded page-1 lookup when no cached head applies.
    cached_head = None
    if page > 1 and pages and type(pages.get("1")) is dict:
        first_page = pages["1"]
        if (_installed_fingerprint(installed) is None
                or _installed_fingerprint(first_page.get("installed"))
                == _installed_fingerprint(installed)):
            head = first_page.get("main_sha")
            if isinstance(head, str) and re.fullmatch(r"[a-f0-9]{40}", head):
                cached_head = head
    overview = release_center.release_overview(fetch, page=page, deployed=deployed,
                                               artifacts=artifacts, now=now_dt,
                                               installed=installed, head_sha=cached_head)
    overview["state"] = "available"
    overview["auth"] = auth
    if auth == "app":
        overview["app_permissions"] = list(GITHUB_APP_PERMISSIONS)
    if cache:
        pages = dict(pages or {})
        pages[str(page)] = overview
        _cache_write(cache_path, stamp, pages)
    return overview


# Release operations evidence (dispatch latch/history, request, receipt,
# closeout and ledger). Exact keys only: the correlation_id in the latch
# selects the immutable history/request/receipt/closeout objects, so no
# ListBucket permission is needed. Every read is fail-closed per element:
# a missing, unreadable or invalid object yields unknown for that element,
# never breaks the overview and never proves absence (a 404/403 on the
# latch alone is not proof that no dispatch exists).
RELEASE_LEDGER_KEY = "observability/releases/ledger.jsonl"
RELEASE_LATCH_KEY = "observability/releases/production/dispatch-latch.json"
RELEASE_HISTORY_PREFIX = "observability/releases/production/dispatch-history/"
RELEASE_CLOSEOUT_PREFIX = "observability/releases/production/dispatch-closeout/"
RELEASE_RECEIPT_PREFIX = "observability/releases/production/receipts/"
RELEASE_REQUEST_PREFIX = "observability/releases/production/requests/"
RELEASE_OPS_MAX_BYTES = 8192
RELEASE_LEDGER_MAX_BYTES = 1048576
_RELEASE_CID = re.compile(r"[a-f0-9]{64}")
_RELEASE_SHA = re.compile(r"[a-f0-9]{40}")
_RELEASE_COMMAND = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_RELEASE_PHASES = ("reserved", "send-intent", "command-recorded",
                   "reconciliation-required", "cancelled-before-send")
_RELEASE_LEDGER_STATES = ("requested", "validated", "blocked", "dispatched",
                          "running", "verifying", "succeeded", "failed", "rolled-back")
_RELEASE_RECEIPT_CHECKS = frozenset(("runtime_inventory", "wordpress", "woocommerce",
                                     "mariadb", "bakata_core", "proxy", "security"))


def _release_ops_stamp(value, now):
    try:
        stamp = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    if stamp.tzinfo is None or stamp > now + dt.timedelta(seconds=300):
        return None
    return stamp.astimezone(dt.timezone.utc).isoformat()


def _release_ops_positive(value):
    return type(value) is int and 0 < value < 10**16


def _release_ops_version_suffix(value):
    if (isinstance(value, str) and 0 < len(value) <= 1024 and value != "null"
            and all(33 <= ord(char) <= 126 for char in value)):
        return value[-8:]
    return None


def _release_ops_read(client, bucket, key, max_bytes):
    obj = client.get_object(Bucket=bucket, Key=key,
                            ExpectedBucketOwner=os.environ["AWS_ACCOUNT_ID"])
    stream = obj["Body"]
    try:
        size = obj.get("ContentLength")
        if type(size) is not int or not 0 < size <= max_bytes:
            raise ValueError("invalid-release-object")
        raw = stream.read(max_bytes + 1)
        if type(raw) is not bytes or len(raw) != size:
            raise ValueError("invalid-release-object")
        return raw, _release_ops_version_suffix(obj.get("VersionId"))
    finally:
        stream.close()


def _release_ops_json(client, bucket, key):
    raw, version = _release_ops_read(client, bucket, key, RELEASE_OPS_MAX_BYTES)
    return json.loads(raw.decode("utf-8")), version


def _release_ops_latch(value, now):
    if (type(value) is not dict
            or set(value) != {"schema", "target", "correlation_id", "request_sha256",
                              "generation", "nonce", "run_id", "run_attempt", "phase",
                              "command_id", "updated_at", "execution_authorized"}
            or value.get("schema") != "bakata-control-prod-dispatch-latch-v1"
            or value.get("target") != "production"
            or value.get("execution_authorized") is not False
            or not isinstance(value.get("correlation_id"), str)
            or not _RELEASE_CID.fullmatch(value["correlation_id"])
            or not isinstance(value.get("request_sha256"), str)
            or not _RELEASE_CID.fullmatch(value["request_sha256"])
            or not isinstance(value.get("nonce"), str)
            or not _RELEASE_CID.fullmatch(value["nonce"])
            or not _release_ops_positive(value.get("generation"))
            or not _release_ops_positive(value.get("run_id"))
            or not _release_ops_positive(value.get("run_attempt"))
            or value.get("phase") not in _RELEASE_PHASES
            or not (value.get("command_id") is None
                    or (isinstance(value.get("command_id"), str)
                        and _RELEASE_COMMAND.fullmatch(value["command_id"])))):
        return None
    stamp = _release_ops_stamp(value.get("updated_at"), now)
    if stamp is None:
        return None
    if value["phase"] == "command-recorded" and value["command_id"] is None:
        return None
    if (value["phase"] in ("reserved", "send-intent", "cancelled-before-send")
            and value["command_id"] is not None):
        return None
    # The nonce and request digest are validated above and never returned.
    return {"generation": value["generation"], "phase": value["phase"],
            "run_id": value["run_id"], "run_attempt": value["run_attempt"],
            "correlation_id": value["correlation_id"],
            "command_id": value["command_id"], "updated_at": stamp}


def _release_ops_history(value, dispatch, now):
    if type(value) is not dict or value.get("schema") != "bakata-control-dispatch-admission-v1":
        return None
    claim = _release_ops_latch(value.get("claim"), now)
    if (claim is None or claim["correlation_id"] != dispatch["correlation_id"]
            or claim["generation"] != dispatch["generation"]
            or claim["run_id"] != dispatch["run_id"]
            or claim["run_attempt"] != dispatch["run_attempt"]):
        return None
    suffix = _release_ops_version_suffix(value.get("request_version"))
    if suffix is None:
        return None
    return {"state": "admitted", "generation": claim["generation"],
            "run_id": claim["run_id"], "run_attempt": claim["run_attempt"],
            "request_version_suffix": suffix}


def _release_ops_request(value, cid, now):
    if (type(value) is not dict
            or value.get("schema") != "bakata-control-request-reservation-v1"
            or value.get("correlation_id") != cid or value.get("target") != "production"
            or value.get("deployment_authorized") is not False
            or value.get("deployment_performed") is not False):
        return None
    sha = value.get("sha")
    pins = ("ci_run", "ci_attempt", "publisher_run", "publisher_attempt", "artifact_id")
    if (not isinstance(sha, str) or not _RELEASE_SHA.fullmatch(sha)
            or not all(_release_ops_positive(value.get(key)) for key in pins)):
        return None
    try:
        expected = release_center.correlation_id(
            sha, "production", value["ci_run"], value["ci_attempt"], value["artifact_id"])
    except Exception:
        return None
    if expected != cid:
        return None
    stamp = _release_ops_stamp(value.get("created"), now)
    if stamp is None:
        return None
    # The operator subject and pin digests stay in S3; only the SHA is shown.
    return {"sha": sha, "created": stamp,
            "state": value.get("state") if value.get("state") in _RELEASE_LEDGER_STATES else "unknown"}


def _release_ops_receipt(value, dispatch, now):
    if (type(value) is not dict
            or value.get("schema") != "bakata-control-prod-receipt-v1"
            or value.get("correlation_id") != dispatch["correlation_id"]
            or value.get("target") != "production"
            or not isinstance(value.get("sha"), str)
            or not _RELEASE_SHA.fullmatch(value["sha"])
            or value.get("state") not in _RELEASE_LEDGER_STATES
            or value.get("run_id") != dispatch["run_id"]
            or value.get("run_attempt") != dispatch["run_attempt"]
            or not isinstance(value.get("command_id"), str)
            or not _RELEASE_COMMAND.fullmatch(value["command_id"])
            or (dispatch["command_id"] is not None
                and value["command_id"] != dispatch["command_id"])
            or type(value.get("checks")) is not dict or not value["checks"]
            or not set(value["checks"]) <= _RELEASE_RECEIPT_CHECKS
            or any(check not in ("pass", "fail") for check in value["checks"].values())):
        return None
    stamp = _release_ops_stamp(value.get("observed_at"), now)
    if stamp is None:
        return None
    # Runtime/backup/restore digests stay in S3; only counts are reported.
    return {"sha": value["sha"], "state": value["state"],
            "command_id": value["command_id"], "observed_at": stamp,
            "checks_passed": sum(check == "pass" for check in value["checks"].values()),
            "checks_total": len(value["checks"])}


def _release_ops_closeout(value, dispatch, now):
    if (type(value) is not dict
            or value.get("schema") != "bakata-control-dispatch-closeout-v1"
            or value.get("correlation_id") != dispatch["correlation_id"]
            or value.get("generation") != dispatch["generation"]
            or value.get("outcome") != "succeeded-verified"
            or value.get("execution_authorized") is not False
            or not isinstance(value.get("command_id"), str)
            or not _RELEASE_COMMAND.fullmatch(value["command_id"])
            or (dispatch["command_id"] is not None
                and value["command_id"] != dispatch["command_id"])
            or not isinstance(value.get("receipt_sha256"), str)
            or not _RELEASE_CID.fullmatch(value["receipt_sha256"])
            or not isinstance(value.get("admission_sha256"), str)
            or not _RELEASE_CID.fullmatch(value["admission_sha256"])):
        return None
    suffix = _release_ops_version_suffix(value.get("receipt_version"))
    stamp = _release_ops_stamp(value.get("closed_at"), now)
    if suffix is None or stamp is None:
        return None
    return {"outcome": value["outcome"], "generation": value["generation"],
            "command_id": value["command_id"], "closed_at": stamp,
            "receipt_version_suffix": suffix}


def _release_ops_ledger(text, now, installed_sha=None):
    # installed_sha is the observed production release; anything else is
    # treated as unknown (never inferred from the ledger itself).
    if not (isinstance(installed_sha, str) and _RELEASE_SHA.fullmatch(installed_sha)):
        installed_sha = None
    unavailable = {"state": "unavailable", "entries": 0, "latest": [],
                   "rollback_target": None, "previous_verified": None}
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        if len(line) > 4096:
            return unavailable
        try:
            value = json.loads(line)
        except Exception:
            return unavailable
        if (type(value) is not dict
                or value.get("schema") != "bakata-control-release-ledger-entry-v1"
                or not isinstance(value.get("correlation_id"), str)
                or not _RELEASE_CID.fullmatch(value["correlation_id"])
                or not isinstance(value.get("sha"), str)
                or not _RELEASE_SHA.fullmatch(value["sha"])
                or value.get("target") not in ("production", "qa")
                or value.get("state") not in _RELEASE_LEDGER_STATES
                or type(value.get("verified")) is not bool
                or (value["verified"] and value["state"] != "succeeded")):
            return unavailable
        stamp = _release_ops_stamp(value.get("created"), now)
        if stamp is None:
            return unavailable
        clean = {"correlation_id": value["correlation_id"], "sha": value["sha"],
                 "target": value["target"], "state": value["state"],
                 "verified": value["verified"], "created": stamp}
        for key in ("run_id", "run_attempt", "artifact_id"):
            if key in value:
                if not _release_ops_positive(value[key]):
                    return unavailable
                clean[key] = value[key]
        if "rollback_of" in value:
            if not isinstance(value["rollback_of"], str) or not _RELEASE_SHA.fullmatch(value["rollback_of"]):
                return unavailable
            clean["rollback_of"] = value["rollback_of"]
        if "note" in value:
            if not isinstance(value["note"], str) or not re.fullmatch(r"[a-z0-9-]{0,40}", value["note"]):
                return unavailable
            clean["note"] = value["note"]
        rows.append(clean)
        if len(rows) > 10000:
            return unavailable
    # Rollback semantics over ALL parsed rows (release_ledger.rollback_target):
    # newest verified production success, and newest such success that is not
    # the installed release. Computed before truncating to the latest window
    # (20 entries stays well within the 1 MiB input / 4096-byte line caps).
    previous_verified = None
    rollback_target = None
    for row in reversed(rows):
        if (row["target"] == "production" and row["state"] == "succeeded"
                and row["verified"] is True):
            if previous_verified is None:
                previous_verified = row["sha"]
            if rollback_target is None and row["sha"] != installed_sha:
                rollback_target = row["sha"]
            if previous_verified is not None and rollback_target is not None:
                break
    return {"state": "observed", "entries": len(rows),
            "latest": list(reversed(rows[-20:])),
            "rollback_target": rollback_target,
            "previous_verified": previous_verified}


def release_operations_evidence(client, bucket, now, installed_sha=None):
    # Sanitized dispatch/receipt/closeout/ledger view; never raises.
    result = {"state": "unknown", "dispatch": None, "history": None,
              "request": None, "receipt": None, "closeout": None,
              "ledger": {"state": "unavailable", "entries": 0, "latest": [],
                         "rollback_target": None, "previous_verified": None}}
    if client is None or not bucket:
        return result
    # The ledger has a fixed key and is read independently: its current
    # absence (404) or a denied read degrades only this element.
    try:
        raw, _version = _release_ops_read(client, bucket, RELEASE_LEDGER_KEY,
                                          RELEASE_LEDGER_MAX_BYTES)
        result["ledger"] = _release_ops_ledger(raw.decode("utf-8"), now, installed_sha)
    except Exception:
        pass
    try:
        value, version = _release_ops_json(client, bucket, RELEASE_LATCH_KEY)
        dispatch = _release_ops_latch(value, now)
    except Exception:
        return result
    if dispatch is None:
        return result
    dispatch = dict(dispatch, version_suffix=version)
    result["dispatch"] = dispatch
    result["state"] = "observed"
    cid = dispatch["correlation_id"]
    for prefix, sanitizer, field in (
            (RELEASE_HISTORY_PREFIX, lambda v: _release_ops_history(v, dispatch, now), "history"),
            (RELEASE_REQUEST_PREFIX, lambda v: _release_ops_request(v, cid, now), "request"),
            (RELEASE_RECEIPT_PREFIX, lambda v: _release_ops_receipt(v, dispatch, now), "receipt"),
            (RELEASE_CLOSEOUT_PREFIX, lambda v: _release_ops_closeout(v, dispatch, now), "closeout")):
        try:
            value, version = _release_ops_json(client, bucket, prefix + cid + ".json")
            sanitized = sanitizer(value)
        except Exception:
            continue
        if sanitized is not None:
            result[field] = dict(sanitized, version_suffix=version)
    return result


def read_agents(client,bucket,now):
    unknown=bab_aggregate.aggregate(None)
    if "sessions" not in unknown:
        unknown=dict(unknown,sessions={"active":None,"unknown":None})
    if not bucket:
        return unknown
    try:
        obj=client.get_object(Bucket=bucket,Key=BAB_KEY,ExpectedBucketOwner=os.environ["AWS_ACCOUNT_ID"])
        stream=obj["Body"]
        try:
            if not 0 < obj.get("ContentLength",0) <= P0_MAX_BYTES:
                return unknown
            raw=stream.read(P0_MAX_BYTES+1)
        finally:
            stream.close()
        if len(raw)>P0_MAX_BYTES:
            return unknown
        view=bab_aggregate.aggregate(json.loads(raw),now)
        # Pass sessions through explicitly: valid aggregates already carry
        # {active, unknown}; the unknown shape gains null sessions here so
        # consumers never have to guess a missing key.
        if type(view) is dict and "sessions" not in view:
            view=dict(view,sessions={"active":None,"unknown":None})
        return view
    except Exception as exc:
        if _evidence_absent(exc):
            return {"state":"missing","captured":None,"agents":None,"counts":None,
                    "sessions":{"active":None,"unknown":None}}
        return unknown


def failure_reason(exc):
    """Fixed, non-secret classification of a backend failure."""
    import re
    import urllib.error
    if isinstance(exc, urllib.error.HTTPError):
        return "github-http-" + str(exc.code)
    if isinstance(exc, ValueError) and re.fullmatch(r"[a-z0-9-]{3,40}", str(exc)):
        code = str(exc)
        return code if code.startswith("github-") else "github-" + code
    name = "".join(ch for ch in type(exc).__name__.lower() if ch.isalnum())[:30]
    return "github-" + (name or "unavailable")


def release_operator(event):
    if os.environ.get("RELEASE_REQUESTS_ENABLED") != "true":
        return None
    return release_request_api.operator(
        event, issuer=os.environ.get("ISSUER"), client_id=os.environ.get("CLIENT_ID"),
        owner_sub=os.environ.get("RELEASE_OWNER_SUB"))


def release_requests(event, context):
    """Dedicated Lambda; no execution route and no write-capable GitHub token."""
    if release_operator(event) is None:
        return response(403, {"error": "forbidden"})
    if event.get("routeKey") not in (release_request_api.PREPARE,
                                    release_request_api.CREATE, release_request_api.READ):
        return response(404, {"error": "not_found"})
    if (os.environ.get("AWS_ACCOUNT_ID") != release_request_api.ACCOUNT
            or os.environ.get("P0_BUCKET") != release_request_api.BUCKET):
        return response(503, {"error": "request_unavailable"})
    try:
        import boto3
        from botocore.config import Config
        s3 = boto3.client("s3", region_name=REGION, config=Config(
            retries={"total_max_attempts": 1}, connect_timeout=3, read_timeout=5))
        if not release_request_api.verify_storage_guards(s3):
            return response(503, {"error": "request_storage_unverified"})
        now = dt.datetime.now(dt.timezone.utc)
        token, mode = github_auth(now)
        if mode != "app" or not token:
            return response(503, {"error": "github_auth_unavailable"})
        def read_github(path):
            return github_fetch(path, "GET", None, token)
        return release_request_api.handle(
            event, github=read_github, storage=release_request_api.S3Requests(s3),
            issuer=os.environ["ISSUER"], client_id=os.environ["CLIENT_ID"],
            owner_sub=os.environ["RELEASE_OWNER_SUB"], now=now)
    except Exception:
        return response(503, {"error": "request_unavailable"})


def overview(event, context):
    if not authorized(event):
        return response(403,{"error":"forbidden"})
    params = event.get("queryStringParameters") or {}
    page = params.get("page", "1") if isinstance(params, dict) else "1"
    if not isinstance(page, str) or not page.isdigit() or not 1 <= int(page) <= 20:
        return response(400, {"error": "invalid_page"})
    page = int(page)
    try:
        import boto3
        data=collect(boto3.client("lightsail",region_name=REGION))
        try:
            data["p0"]=read_p0(boto3.client("s3",region_name=REGION),os.environ.get("P0_BUCKET"),dt.datetime.now(dt.timezone.utc))
        except Exception:
            data["p0"]=p0_evidence(None,dt.datetime.now(dt.timezone.utc))
        decorate_environments(data["environments"], data["p0"])
        try:
            data["p1"]=read_p1(boto3.client("s3",region_name=REGION),os.environ.get("P0_BUCKET"),dt.datetime.now(dt.timezone.utc))
        except Exception:
            data["p1"]=p1_evidence(None,dt.datetime.now(dt.timezone.utc))
        try:
            data["p2"]=read_p2(boto3.client("s3",region_name=REGION),os.environ.get("P0_BUCKET"),dt.datetime.now(dt.timezone.utc))
        except Exception:
            data["p2"]=p2_evidence(None,dt.datetime.now(dt.timezone.utc))
        if data["p2"].get("agents") is not None:
            qa=next((row for row in data["environments"] if row["environment"]=="qa"),{})
            data["p2"]["agents"]["provisioned"]=bool(qa.get("provisioned"))
            data["p2"]["agents"]["availability"]=("available" if qa.get("provisioned")
                                                 else "not-provisioned")
        try:
            installed_rows=installed_release(data["p0"], data["environments"])
        except Exception:
            installed_rows=installed_release(None,None)
        installed_sha=(installed_rows.get("production") or {}).get("sha")
        try:
            artifacts=(data["p1"].get("repository") or {}).get("store_artifacts")
            data["github"] = release_center_evidence(
                page=page, artifacts=artifacts, installed=installed_rows)
        except Exception as exc:
            # Never leak exception text, tokens or raw responses.
            data["github"] = {"state": "unavailable", "reason": failure_reason(exc)}
        try:
            data["release_operations"]=release_operations_evidence(boto3.client("s3",region_name=REGION),os.environ.get("P0_BUCKET"),dt.datetime.now(dt.timezone.utc),installed_sha=installed_sha)
        except Exception:
            data["release_operations"]=release_operations_evidence(None,None,dt.datetime.now(dt.timezone.utc),installed_sha=installed_sha)
        try:
            data["agents"]=read_agents(boto3.client("s3",region_name=REGION),os.environ.get("P0_BUCKET"),dt.datetime.now(dt.timezone.utc))
        except Exception:
            data["agents"]=bab_aggregate.aggregate(None)
        if release_operator(event) is not None and data.get("github", {}).get("auth") == "app":
            data["release_requests"] = {"state":"enabled","execution_enabled":False}
        return response(200,data)
    except Exception:
        # No SDK exception text, credential, request or token in response/logs.
        return response(503,{"error":"inventory_unavailable"})

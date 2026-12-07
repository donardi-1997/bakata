"""Public login shell and separately authorized read-only overview Lambda."""
import datetime as dt
import json
import os
from pathlib import Path

from bakata_ops_inventory import ENVIRONMENTS, REGION, network_summary

ROOT = Path(__file__).resolve().parent
GROUP = "bakata-control-readers"
SCOPE = "bakata-control/read"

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
        return response(200,{"origin":selected,"authOrigin":origin,"clientId":os.environ["CLIENT_ID"]})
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
        reader = groups in (GROUP, "["+GROUP+"]", '["'+GROUP+'"]', [GROUP])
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

def collect(client):
    # Fixed region, bounded inventory. No raw AWS payload or IP/ARN leaves Lambda.
    rows=pages(client,"get_instances","instances")
    ips=pages(client,"get_static_ips","staticIps")
    snaps=pages(client,"get_instance_snapshots","instanceSnapshots")
    selected={}
    for key,label,desired,aliases,url in ENVIRONMENTS:
        matches=[x for x in rows if x.get("name") in aliases]
        item={"environment":key,"label":label,"desired":desired,"url":url,
              "actual":None,"tag":None,"state":"unknown","static":None,"snapshots":None}
        if len(matches)==1:
            row=matches[0]
            tags={x.get("key"):x.get("value") for x in row.get("tags",[])}
            if tags.get("Project")=="bakata" and row.get("location",{}).get("regionName")==REGION:
                state=row.get("state",{}).get("name")
                tag=tags.get("Environment")
                item.update(actual=row["name"],tag=tag if tag in ("production","development","qa") else "unknown",
                            state=state if state in ("running","stopped","pending","stopping") else "unknown",
                            static=row.get("isStaticIp") is True,
                            snapshots=sum(x.get("fromInstanceName")==row["name"] and x.get("state")=="available" for x in snaps))
        selected[key]=item
    network=network_summary(selected,ips)
    for key,item in selected.items():
        item["network"]=network[key]["state"]
    return {"captured":dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "instance_count":len(rows),"environments":list(selected.values()),
            "scope":"aws-inventory-only","deploy_enabled":False}

def overview(event, context):
    if not authorized(event):
        return response(403,{"error":"forbidden"})
    try:
        import boto3
        return response(200,collect(boto3.client("lightsail",region_name=REGION)))
    except Exception:
        # No SDK exception text, credential, request or token in response/logs.
        return response(503,{"error":"inventory_unavailable"})

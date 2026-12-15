#!/usr/bin/env python3
"""Local, read-only Bakatá control plane. No web credentials or deploy actions."""
import argparse
import datetime as dt
import html
import ipaddress
import json
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = "donardi-1997/bakata"
GH = "https://github.com/" + REPO
from bakata_ops_inventory import REGION, ENVIRONMENTS, network_summary, migration_assessment, LEGACY_DEPENDENCIES
from bakata_ops_release_history import collect_history, collect_job_summaries
from bakata_ops_journal import PRODUCTION_PROBE, parse_fields, assess
SHA = re.compile(r"^[0-9a-f]{40}$")
ACCOUNT = re.compile(r"^[0-9]{12}$")
STATUSES = {"success": "Correcto", "failure": "Fallido", "error": "Error", "in_progress": "En ejecución",
            "queued": "En cola", "pending": "Pendiente", "cancelled": "Cancelado", "inactive": "Inactivo",
            "skipped": "Omitido", "running": "Encendida", "stopped": "Detenida",
            "not-provisioned": "No aprovisionado", "unknown": "Sin verificar"}
ENV_NAMES = {"production": "production", "prod": "production", "qa": "qa", "staging": "qa"}

def esc(value):
    return html.escape(str(value if value is not None else "—"), quote=True)

def command_json(args):
    # Fixed commands and no shell. Never render stderr, command environments, or credentials.
    try:
        result = subprocess.run(args, check=True, capture_output=True, text=True, timeout=18)
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise RuntimeError("Fuente no disponible") from exc

def aws(profile, *args):
    return command_json(["aws", "--profile", profile, "--region", REGION, "--output", "json", "--no-cli-pager", *args])

def github(path):
    return command_json(["gh", "api", "--hostname", "github.com", "--method", "GET", "repos/" + REPO + "/" + path])

def stamp():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

def select_instances(rows):
    result = {}
    for key, label, desired, aliases, url in ENVIRONMENTS:
        if not aliases:
            result[key] = {"state": "not-provisioned", "actual": None, "tag": None,
                           "static": None, "note": "No aprovisionado"}
            continue
        matches = [r for r in rows if r.get("name") in aliases]
        if len(matches) != 1:
            result[key] = {"state": "unknown", "actual": None, "tag": None, "static": None,
                           "note": "Identidad ambigua" if matches else "No encontrada"}
            continue
        row = matches[0]
        tags = {t.get("key"): t.get("value") for t in row.get("tags", [])}
        if str(tags.get("Project", "")).lower() != "bakata" or row.get("location", {}).get("regionName") != REGION:
            result[key] = {"state": "unknown", "actual": None, "tag": None, "static": None,
                           "note": "Identidad del proyecto no verificada"}
            continue
        result[key] = {"state": row.get("state", {}).get("name", "unknown"), "actual": row["name"],
                       "tag": tags.get("Environment"), "static": row.get("isStaticIp"),
                       "note": "Nombre histórico" if row["name"] != desired else "Nombre esperado"}
    return result

def run_summary(row):
    rid = row.get("id")
    if not isinstance(rid, int) or isinstance(rid, bool) or rid <= 0:
        return None
    sha = row.get("head_sha", "")
    path = str(row.get("path", "")).split("@", 1)[0]
    kind = ("Plan de promoción" if path.endswith("bpr-promotion.yml") or path.endswith("bpr-qa-consumer.yml")
            else "BQI · no Lightsail" if path.endswith("qa-deploy.yml")
            else "Artefacto de release" if path.endswith("bpr-release-artifact.yml") or path.endswith("bpr-release-handoff.yml")
            else "Validación / workflow")
    return {"id": rid, "name": str(row.get("name", "Workflow"))[:120], "branch": str(row.get("head_branch", ""))[:100],
            "sha": sha if isinstance(sha, str) and SHA.fullmatch(sha) else None,
            "state": row.get("conclusion") or row.get("status") or "unknown", "kind": kind,
            "time": str(row.get("created_at", ""))[:30]}

def deployment_summary(row, statuses):
    raw = row.get("environment")
    env = ENV_NAMES.get(raw) if isinstance(raw, str) else None
    if not env:
        return None
    sha = row.get("sha", "")
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        return None
    latest = statuses[0] if statuses else {}
    return {"environment": env, "sha": sha, "state": latest.get("state", "unknown"),
            "time": str(latest.get("created_at", row.get("created_at", "")))[:30]}

def collect(profile, account):
    data = {"captured": stamp(), "instances": {}, "runs": [], "deployments": [], "main": None,
            "sources": {"aws": False, "github": False, "deployments": False, "snapshots": False},
            "instance_count": None, "snapshots": {}, "network": {}}
    try:
        identity = aws(profile, "sts", "get-caller-identity")
        if identity.get("Account") != account:
            raise RuntimeError("Cuenta AWS no coincide")
        rows = aws(profile, "lightsail", "get-instances").get("instances", [])
        data["instances"] = select_instances(rows)
        data["instance_count"] = len(rows)
        data["sources"]["aws"] = True
    except (RuntimeError, TypeError, AttributeError):
        pass
    if data["sources"]["aws"]:
        try:
            addresses = aws(profile, "lightsail", "get-static-ips")["staticIps"]
            data["network"] = network_summary(data["instances"], addresses)
            data["sources"]["network"] = True
        except (RuntimeError, TypeError, AttributeError, KeyError):
            data["sources"]["network"] = False
        try:
            snapshots = aws(profile, "lightsail", "get-instance-snapshots").get("instanceSnapshots", [])
            for key, _, _, aliases, _ in ENVIRONMENTS:
                entries = [r for r in snapshots if r.get("fromInstanceName") in aliases and r.get("state") == "available"]
                entries.sort(key=lambda r: str(r.get("createdAt", "")), reverse=True)
                data["snapshots"][key] = {"count": len(entries), "latest": str(entries[0].get("createdAt", ""))[:40] if entries else None}
            data["sources"]["snapshots"] = True
        except (RuntimeError, TypeError, AttributeError, KeyError):
            pass
    try:
        main = github("branches/main")["commit"]["sha"]
        if not isinstance(main, str) or not SHA.fullmatch(main):
            raise RuntimeError("SHA no válido")
        runs = github("actions/runs?per_page=30")["workflow_runs"]
        data["main"] = main
        data["runs"] = [s for row in runs if (s := run_summary(row))]
        data["sources"]["github"] = True
    except (RuntimeError, KeyError, TypeError, AttributeError):
        pass
    try:
        rows = github("deployments?per_page=20")
        selected = [r for r in rows if isinstance(r.get("environment"), str) and r["environment"] in ENV_NAMES][:6]
        summaries = []
        for row in selected:
            rid = row.get("id")
            if not isinstance(rid, int) or isinstance(rid, bool) or rid <= 0:
                continue
            entry = deployment_summary(row, github(f"deployments/{rid}/statuses?per_page=1"))
            if entry:
                summaries.append(entry)
        data["deployments"] = summaries
        data["sources"]["deployments"] = True
    except (RuntimeError, TypeError, AttributeError, KeyError):
        pass
    data["release_history"], data["release_sources"] = collect_history(github)
    data["release_jobs"] = collect_job_summaries(github, data["release_history"])
    return data

# The observation command is fixed per environment. It is invoked only by
# the explicit local CLI option, never by an HTTP request. No deploy authority
# is granted by this dashboard; the local operator must already have SSM access.
# Host-owned runtime layout for the opt-in observation. The SSM target and
# hostname come from the live inventory; these paths/containers must be
# reconciled with A3 before using --observe-hosts. TEST has no host entry.
HOST_SETTINGS = {
    "production": ("/srv/bakata/current", "bakata-recovery-wp-v3-20261208", "bakata-recovery-db-v3-20261208", "git"),
}
OBSERVATION_TTL = 900

def host_targets(rows, managed):
    selected = select_instances(rows)
    result = {}
    for key, _, _, _, _ in ENVIRONMENTS:
        actual = selected[key].get("actual")
        if not actual:
            continue
        row = next(r for r in rows if r.get("name") == actual)
        try:
            ip = ipaddress.IPv4Address(row.get("privateIpAddress"))
            if not ip.is_private:
                continue
        except (ValueError, TypeError):
            continue
        hostname = "ip-" + str(ip).replace(".", "-")
        matches = [r for r in managed if r.get("PingStatus") == "Online"
                   and str(r.get("ComputerName", "")).split(".", 1)[0] == hostname
                   and re.fullmatch(r"mi-[0-9a-f]{8,32}", str(r.get("InstanceId", "")))]
        if len(matches) == 1:
            result[key] = (matches[0]["InstanceId"], hostname, actual)
    if len({r[0] for r in result.values()}) != len(result):
        return {}
    return result

def probe_command(key, hostname):
    if key not in HOST_SETTINGS:
        raise ValueError("target-not-provisioned")
    path, wp, db, git = HOST_SETTINGS[key]
    if not re.fullmatch(r"ip-[0-9]{1,3}(?:-[0-9]{1,3}){3}", hostname):
        raise ValueError("Host inválido")
    url = next(e[4] for e in ENVIRONMENTS if e[0] == key)
    if not url:
        raise ValueError("target-not-provisioned")
    base = f"""set -eu
test "$(hostname -s)" = {hostname}
cd {path}
printf 'HOST %s\\n' "$(hostname -s)"
printf 'HEAD %s\\n' "$({git} rev-parse HEAD)"
printf 'TRACKED_DIRTY %s\\n' "$({git} status --porcelain --untracked-files=no | wc -l)"
printf 'RAM_KIB %s\\n' "$(awk '/MemTotal:/{{print $2}}' /proc/meminfo)"
printf 'RAM_AVAILABLE_KIB %s\\n' "$(awk '/MemAvailable:/{{print $2}}' /proc/meminfo)"
printf 'DISK %s\\n' "$(df -Pk . | awk 'NR==2{{print $2,$4}}')"
printf 'WP '; docker inspect --format '{{{{.State.Status}}}} {{{{if .State.Health}}}}{{{{.State.Health.Status}}}}{{{{else}}}}no-healthcheck{{{{end}}}}' {wp}
printf 'DB '; docker inspect --format '{{{{.State.Status}}}} {{{{if .State.Health}}}}{{{{.State.Health.Status}}}}{{{{else}}}}no-healthcheck{{{{end}}}}' {db}
printf 'HTTP '; curl -sS --max-time 10 -o /dev/null -w '%{{http_code}}\\n' {url}/
"""
    return base + (PRODUCTION_PROBE if key == "production" else "printf 'RELEASE_JOURNAL not-configured\\nLAST_SUCCESS unknown\\n'\n")

def parse_observation(result, hostname, actual):
    if result.get("Status") != "Success" or result.get("ResponseCode") != 0:
        return None
    raw = result.get("StandardOutputContent", "")
    if not isinstance(raw, str) or len(raw) > 4096:
        return None
    fields = {}
    for line in raw.splitlines():
        key, sep, value = line.partition(" ")
        if not sep or key in fields:
            return None
        fields[key] = value.strip()
    required = {"HOST","HEAD","TRACKED_DIRTY","RAM_KIB","RAM_AVAILABLE_KIB","DISK","WP","DB","HTTP"}
    optional = {"RELEASE_JOURNAL","LAST_SUCCESS"}
    if set(fields) not in (required,required|optional):
        return None
    journal = parse_fields(fields, actual == "bakata-prod-4gb")
    if journal is None:
        return None
    if fields["HOST"] != hostname or not SHA.fullmatch(fields["HEAD"]):
        return None
    try:
        dirty, ram, available, http = (int(fields[k]) for k in ("TRACKED_DIRTY","RAM_KIB","RAM_AVAILABLE_KIB","HTTP"))
        disk, free = map(int, fields["DISK"].split())
        if not (0 <= dirty <= 100000 and 0 < ram <= 10**12 and 0 <= available <= ram
                and 0 < disk <= 10**14 and 0 <= free <= disk and 100 <= http <= 599):
            return None
    except (ValueError, TypeError):
        return None
    for k in ("WP","DB"):
        if not re.fullmatch(r"(running|exited|paused|restarting|created|dead) (healthy|unhealthy|starting|no-healthcheck)", fields[k]):
            return None
    try:
        captured = dt.datetime.fromisoformat(str(result["ExecutionEndDateTime"]).replace("Z","+00:00"))
        if captured.tzinfo is None:
            return None
    except (KeyError, ValueError):
        return None
    return {"actual": actual, "sha": fields["HEAD"], "dirty": dirty, "ram_pct": round(100*(ram-available)/ram),
            "disk_pct": round(100*(disk-free)/disk), "wp": fields["WP"], "db": fields["DB"],
            "http": http, "captured": captured.isoformat(timespec="seconds"), **journal}

def observation_fresh(observation, actual, now=None):
    if not observation or observation.get("actual") != actual or not actual:
        return False
    try:
        age = ((now or dt.datetime.now(dt.timezone.utc)) - dt.datetime.fromisoformat(observation["captured"])).total_seconds()
        return 0 <= age <= OBSERVATION_TTL
    except (KeyError, ValueError, TypeError):
        return False

def observe_hosts(profile, account):
    observations = {}
    try:
        if aws(profile, "sts", "get-caller-identity").get("Account") != account:
            return observations
        rows = aws(profile, "lightsail", "get-instances").get("instances", [])
        managed = aws(profile, "ssm", "describe-instance-information").get("InstanceInformationList", [])
        targets = host_targets(rows, managed)
    except (RuntimeError, TypeError, AttributeError, KeyError):
        return observations
    pending = {}
    for key, (iid, hostname, actual) in targets.items():
        try:
            params = json.dumps({"commands":[probe_command(key, hostname)],"executionTimeout":["30"]})
            response = aws(profile, "ssm", "send-command", "--instance-ids", iid, "--document-name",
                           "AWS-RunShellScript", "--comment", "Bakata Control read-only observation",
                           "--parameters", params, "--timeout-seconds", "45")
            cid = response["Command"]["CommandId"]
            if re.fullmatch(r"[0-9a-f-]{36}", cid):
                pending[key] = (iid, hostname, actual, cid)
        except (RuntimeError, KeyError, ValueError, TypeError):
            continue
    deadline = time.monotonic()+40
    while pending and time.monotonic() < deadline:
        for key, (iid, hostname, actual, cid) in list(pending.items()):
            try:
                result = aws(profile, "ssm", "get-command-invocation", "--instance-id", iid, "--command-id", cid)
                if result.get("InstanceId") != iid or result.get("CommandId") != cid:
                    del pending[key]
                    continue
                if result.get("Status") in {"Pending", "InProgress", "Delayed"}:
                    continue
                del pending[key]
                observation = parse_observation(result, hostname, actual)
                if observation:
                    observations[key] = observation
            except (RuntimeError, TypeError, AttributeError, KeyError):
                continue
        if pending:
            time.sleep(2)
    return observations

def pill(state):
    tone = "good" if state in ("success", "running") else "bad" if state in ("failure", "error", "stopped") else "neutral"
    return f'<span class="pill {tone}">{esc(STATUSES.get(state, state))}</span>'

def short(sha):
    return esc(sha[:8]) if isinstance(sha, str) and SHA.fullmatch(sha) else "—"

STYLE = """
:root{color-scheme:light;--bg:#f3f5f2;--ink:#17342f;--muted:#536762;--line:#dce4df;--green:#217451;--paper:#fff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,-apple-system,sans-serif}
a{color:inherit}a:focus-visible,button:focus-visible{outline:3px solid #b66f37;outline-offset:3px}
.layout{max-width:1420px;margin:auto;padding:0 34px 40px}.top{display:flex;justify-content:space-between;align-items:center;padding:22px 0;gap:16px}
.brand{font-size:20px;font-weight:800;letter-spacing:-.6px}.brand small{font-size:12px;letter-spacing:1px;color:var(--muted);display:block;font-weight:600}
nav{display:flex;flex-wrap:wrap;gap:16px;font-size:13px;font-weight:650}nav a{text-decoration:none}.hero{background:#183a32;color:#fff;border-radius:22px;padding:28px 32px;display:flex;justify-content:space-between;align-items:center;gap:24px;margin-bottom:26px}.hero p{color:#c9dfd3;margin:6px 0 0}.hero h1{margin:0;font-size:clamp(24px,4vw,38px);letter-spacing:-1.5px}.eyebrow{font-size:11px;letter-spacing:1.6px;text-transform:uppercase;font-weight:750}.hero .meta{font-size:12px;text-align:right}
h2{font-size:20px;letter-spacing:-.4px;margin:26px 0 12px}.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}.card{background:var(--paper);border:1px solid var(--line);border-radius:18px;padding:22px;min-width:0}.card h3{font-size:22px;margin:5px 0 8px;letter-spacing:-.5px}.card p{margin:6px 0;color:var(--muted)}.head{display:flex;justify-content:space-between;align-items:center;gap:10px}.pill{display:inline-flex;padding:4px 9px;border-radius:999px;font-size:12px;font-weight:700;white-space:nowrap}.good{background:#e5f3e9;color:#1d6444}.bad{background:#fbe5e4;color:#99302c}.neutral{background:#edf0ee;color:#4f615a}
dl{display:grid;grid-template-columns:1fr 1fr;gap:7px 12px;margin:17px 0}dt{color:var(--muted);font-size:12px}dd{margin:0;font-size:13px;font-weight:650;overflow-wrap:anywhere}.buttons{display:flex;flex-wrap:wrap;gap:8px;margin-top:18px}.btn{display:inline-flex;align-items:center;justify-content:center;min-height:42px;padding:8px 13px;border-radius:10px;border:1px solid var(--line);text-decoration:none;font-size:13px;font-weight:650}.primary{background:#214c3d;color:white;border-color:#214c3d}.note{background:#f7f8f5;padding:12px;border-radius:10px;font-size:12px;color:var(--muted);margin:14px 0 0}.statusrow{display:flex;flex-wrap:wrap;gap:10px;margin:0 0 20px}.statusrow span{background:#fff;border:1px solid var(--line);border-radius:8px;padding:8px 11px;font-size:12px}.tablewrap{overflow:auto;border-radius:14px;border:1px solid var(--line);background:white}table{border-collapse:collapse;width:100%;min-width:680px;text-align:left}th,td{padding:12px 15px;border-bottom:1px solid var(--line);font-size:13px;vertical-align:middle}th{font-size:11px;text-transform:uppercase;letter-spacing:.5px;color:var(--muted);background:#f9fbf9}tr:last-child td{border-bottom:0}code{font-size:12px}footer{font-size:12px;color:var(--muted);margin-top:24px}.subtle{font-size:13px;color:var(--muted)}
.meter{margin:10px 0}.meter label{display:flex;justify-content:space-between;color:var(--muted);font-size:12px}.meter progress{width:100%;height:8px;accent-color:#217451}
@media(max-width:760px){.layout{padding:0 16px 30px}.grid{grid-template-columns:1fr}.hero{display:block;padding:22px}.hero .meta{text-align:left;margin-top:14px}.top{align-items:flex-start;flex-direction:column}.card{padding:16px}.head{align-items:flex-start}.btn{min-height:44px}}
"""

def render(data, observations=None):
    observations = observations or {}
    source = data.get("sources", {})
    cards = []
    for key, label, desired, aliases, url in ENVIRONMENTS:
        i = data.get("instances", {}).get(key, {})
        records = [r for r in data.get("deployments", []) if r["environment"] == key]
        record = records[0] if records else {}
        static = "Sí" if i.get("static") is True else "No" if i.get("static") is False else "Sin verificar"
        observation = observations.get(key)
        fresh = observation_fresh(observation, i.get("actual"))
        snapshot = data.get("snapshots", {}).get(key, {})
        snapshot_text = (f"{snapshot['count']} disponibles · {snapshot.get('latest') or 'sin fecha'}"
                         if "count" in snapshot else "Sin verificar")
        if fresh:
            host = observation
            runtime = f'<dt>Commit activo en servidor</dt><dd><code>{short(host["sha"])}</code> · {host["dirty"]} cambios rastreados</dd><dt>WordPress / MariaDB</dt><dd>{esc(host["wp"])} / {esc(host["db"])}</dd><dt>HTTPS</dt><dd>{host["http"]}{" · barrera de acceso" if key=="qa" and host["http"]==401 else ""}</dd><dt>Observado UTC</dt><dd>{esc(host["captured"])}</dd>'
            meters = "".join(f'<div class="meter"><label>{label} <strong>{host[field]}%</strong></label><progress max="100" value="{host[field]}">{host[field]}%</progress></div>' for label, field in (("RAM utilizada","ram_pct"),("Disco utilizado","disk_pct")))
        else:
            runtime = '<dt>Commit activo en servidor</dt><dd>Observación vencida o no disponible</dd>' if observation else '<dt>Commit activo en servidor</dt><dd>Sin verificar</dd>'
            meters = ''
        cards.append(f"""<article class="card"><div class="head"><span class="eyebrow">{esc(label)}</span>{pill(i.get("state","unknown"))}</div>
<h3>{esc(desired)}</h3><p>{esc(url)}</p><dl><dt>Nombre físico AWS</dt><dd>{esc(i.get("actual"))}</dd><dt>Etiqueta AWS Environment</dt><dd>{esc(i.get("tag"))}</dd><dt>IP estática</dt><dd>{static}</dd><dt>Último registro GitHub</dt><dd>{short(record.get("sha"))} · {esc(STATUSES.get(record.get("state"),record.get("state","Sin registro")))}</dd>{runtime}<dt>Snapshots Lightsail</dt><dd>{esc(snapshot_text)}</dd></dl>{meters}
<div class="buttons"><a class="btn primary" href="{url}/">Abrir sitio ↗</a><a class="btn" href="{url}/wp-admin/">WordPress ↗</a><a class="btn" href="{url}/wp-admin/admin.php?page=bakata-intelligence">Intelligence ↗</a></div>
<div class="note">{esc(i.get("note","Inventario no disponible"))}. El estado Lightsail no confirma salud de la aplicación. Un registro GitHub tampoco confirma el SHA instalado.</div></article>""")
    main = data.get("main")
    rows = "".join(f'<tr><td><a href="{GH}/actions/runs/{r["id"]}">{esc(r["name"])}</a></td><td>{esc(r["kind"])}</td><td>{esc(r["branch"])}</td><td><code>{short(r["sha"])}</code></td><td>{pill(r["state"])}</td><td>{esc(r["time"])}</td></tr>' for r in data.get("runs", []))
    dep_rows = "".join(f'<tr><td>{esc("Producción" if r["environment"]=="production" else "Pruebas")}</td><td><code>{short(r["sha"])}</code></td><td>{pill(r["state"])}</td><td>{esc(r["time"])}</td></tr>' for r in data.get("deployments", []))
    source_html = "".join(f'<span>{esc(label)}: <strong>{"Disponible" if source.get(key) else "No disponible"}</strong></span>' for key,label in (("aws","AWS Lightsail"),("github","GitHub Actions"),("deployments","Registro GitHub"),("snapshots","Snapshots AWS"),("network","IP estática")))
    count = data.get("instance_count")
    history_rows = []
    artifact_labels = {"unknown":"Sin verificar","missing":"No listado","expired":"Caducado","listed":"Listado en GitHub"}
    for row in data.get("release_history", []):
        rid, aid = row["run_id"], row["artifact_id"]
        target = {"production":"Producción","qa":"Pruebas"}.get(row["target"],"Sin ambiente")
        artifact = esc(artifact_labels[row["artifact_state"]])
        if aid:
            artifact = f'<a href="{GH}/actions/runs/{rid}/artifacts/{aid}">{artifact}</a>'
        history_rows.append(f'<tr><td>{esc("Preparación" if row["kind"]=="plan" else "Empaquetado")}</td><td>{esc(target)}</td><td><code>{short(row["candidate_sha"])}</code></td><td><a href="{GH}/actions/runs/{rid}">#{rid} · intento {row["attempt"]}</a></td><td>{pill(row["state"])}</td><td>{artifact}</td><td>{esc(row["time"])}</td></tr>')
    history_html = "".join(history_rows) or '<tr><td colspan="7">No hay ejecuciones manuales reconocidas.</td></tr>'
    release_sources = data.get("release_sources", {})
    history_status = "Fuentes consultadas" if len(release_sources)==2 and all(release_sources.values()) else "Fuentes parciales o no disponibles"
    journal_rows = []
    for key, label, _, _, _ in ENVIRONMENTS:
        obs = observations.get(key)
        fresh = observation_fresh(obs, data.get("instances", {}).get(key, {}).get("actual"))
        state, detail = assess(obs, fresh)
        last = obs.get("last_success") if fresh else None
        checkout = obs.get("sha") if fresh else None
        journal_rows.append(f'<tr><td>{esc(label)}</td><td><code>{short(checkout)}</code></td><td><code>{short(last)}</code></td><td>{esc(detail)}</td><td>{pill("failure" if state=="blocked" else "success" if state=="match" else "unknown")}</td></tr>')
    job_rows = "".join(f'<tr><td><a href="{GH}/actions/runs/{r["run_id"]}/job/{r["job_id"]}">#{r["run_id"]} · intento {r["attempt"]}</a></td><td>{esc(r["name"])}</td><td>{pill(r["state"])}</td><td>{esc(r["failed_steps"] or "—")}</td></tr>' for r in data.get("release_jobs", []))
    migration = migration_assessment(data)
    migration_rows = "".join(f'<tr><td>{esc(r["label"])}</td><td>{pill("success" if r["state"]=="verified" else "pending" if r["state"]=="pending" else "failure" if r["state"]=="blocked" else "unknown")}</td><td>{esc(r["detail"])}</td></tr>' for r in migration["checks"])
    dependencies = "".join(f"<li>{esc(item)}</li>" for item in LEGACY_DEPENDENCIES)
    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"><title>Bakatá Control</title><style>{STYLE}</style></head><body><main class="layout">
<header class="top"><div class="brand">bakatá / control<small>INFRAESTRUCTURA &amp; RELEASES</small></div><nav aria-label="Navegación"><a href="#ambientes">Ambientes</a><a href="#migration">Infraestructura</a><a href="#builds">Builds</a><a href="#releases">Releases</a><a href="#journal">Operaciones</a><a href="#deploys">Despliegues</a><a href="{GH}/actions">GitHub ↗</a><a href="https://lightsail.aws.amazon.com/">AWS ↗</a></nav></header>
<section class="hero"><div><div class="eyebrow">Centro de operaciones · solo lectura</div><h1>Tu infraestructura, en un lugar.</h1><p>Producción y pruebas · una sola base de código.</p></div><div class="meta">Captura UTC: {esc(data.get("captured"))}<br>main: <code>{short(main)}</code><br>Recarga la página para actualizar</div></section>
<div class="statusrow">{source_html}<span>Instancias en la región: <strong>{esc(count)}</strong></span></div>
<h2 id="ambientes">Ambientes</h2><div class="grid">{''.join(cards)}</div>
<h2 id="migration">Normalización de infraestructura</h2><p class="subtle">Plan de migración, no autorización de ejecución. El nombre lógico no implica que AWS haya renombrado el recurso.</p><div class="tablewrap" tabindex="0" role="region" aria-label="Preparación de migración"><table><thead><tr><th>Requisito</th><th>Estado</th><th>Detalle</th></tr></thead><tbody>{migration_rows}</tbody></table></div><section class="card"><h3>Dependencias históricas a reconciliar</h3><ul>{dependencies}</ul><p>Inventario inicial, no una lista exhaustiva ni una prueba de retiro. El cambio físico requiere una ventana de mantenimiento y validación de recuperación.</p></section>
<h2 id="builds">Actividad de builds y workflows</h2><p class="subtle">Últimas 30 ejecuciones. CI verde, plan BPR y envío a BQI no son despliegues Lightsail confirmados.</p><div class="tablewrap" tabindex="0" role="region" aria-label="Actividad de workflows"><table><thead><tr><th>Workflow</th><th>Tipo</th><th>Rama</th><th>Commit</th><th>Estado</th><th>UTC</th></tr></thead><tbody>{rows or '<tr><td colspan="6">No hay ejecuciones disponibles.</td></tr>'}</tbody></table></div>
<h2 id="releases">Preparación de releases</h2><p class="subtle">{history_status}. Hasta cuatro ejecuciones manuales por workflow. El SHA solicitado se obtiene del título estructurado, no del commit del runner. Artefacto listado no significa contenido verificado ni despliegue autorizado.</p><div class="buttons"><a class="btn" href="{GH}/actions/workflows/ops-release-plan.yml">Preparar release en GitHub ↗</a><a class="btn" href="{GH}/actions/workflows/bpr-release-artifact.yml">Empaquetado BPR ↗</a></div><div class="tablewrap" tabindex="0" role="region" aria-label="Preparación de releases"><table><thead><tr><th>Etapa</th><th>Ambiente</th><th>SHA solicitado</th><th>Ejecución</th><th>Estado</th><th>Evidencia</th><th>UTC</th></tr></thead><tbody>{history_html}</tbody></table></div>
<h2 id="journal">Registro operativo de releases</h2><p class="subtle">Marcador histórico productivo y checkout observado; no es una prueba de integridad del backup ni un recibo autenticado de despliegue. QA aún no tiene un journal integrado. Una observación vencida no se muestra como actual.</p><div class="tablewrap" tabindex="0" role="region" aria-label="Registro operativo"><table><thead><tr><th>Ambiente</th><th>Checkout</th><th>Último éxito registrado</th><th>Conciliación</th><th>Estado de evidencia</th></tr></thead><tbody>{''.join(journal_rows)}</tbody></table></div>
<h2>Diagnóstico de workflows de release</h2><p class="subtle">Jobs de las dos últimas ejecuciones reconocidas, intento exacto. Enlaces a logs de GitHub; no se descargan ni publican logs crudos.</p><div class="tablewrap" tabindex="0" role="region" aria-label="Diagnóstico de workflows"><table><thead><tr><th>Run / log</th><th>Job</th><th>Estado</th><th>Pasos fallidos</th></tr></thead><tbody>{job_rows or '<tr><td colspan="4">No hay diagnósticos disponibles.</td></tr>'}</tbody></table></div>
<h2 id="deploys">Registro de despliegues GitHub</h2><p class="subtle">Hasta seis registros recientes de ambientes conocidos. No se incluyen BQI ni recibos manuales sin registro. El estado publicado no prueba el runtime actual.</p><div class="tablewrap" tabindex="0" role="region" aria-label="Historial de despliegues"><table><thead><tr><th>Ambiente</th><th>Commit</th><th>Estado registrado</th><th>UTC</th></tr></thead><tbody>{dep_rows or '<tr><td colspan="4">No hay registros disponibles para estos ambientes.</td></tr>'}</tbody></table></div>
<footer>Bakatá Control · Sin tokens en el navegador · Sin botones de ejecución · Servidor local independiente de WordPress.</footer></main></body></html>"""

def serve(profile, account, port, observations=None):
    cache = {"at": 0.0, "page": b""}
    lock = threading.Lock()
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Host") not in {f"localhost:{port}", f"127.0.0.1:{port}"} or self.headers.get("Sec-Fetch-Site") == "cross-site":
                self.send_error(403)
                return
            if self.path != "/":
                self.send_error(404)
                return
            with lock:
                if not cache["page"] or time.monotonic() - cache["at"] >= 30:
                    cache["page"] = render(collect(profile, account), observations).encode("utf-8")
                    cache["at"] = time.monotonic()
                body = cache["page"]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *_):
            pass
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"Bakatá Control: http://127.0.0.1:{port}/ (Ctrl+C para cerrar)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="bakata")
    parser.add_argument("--account", required=True, help="Cuenta AWS esperada (12 dígitos)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--observe-hosts", action="store_true", help="Una observación SSM explícita de solo lectura al iniciar; caduca a los 15 minutos")
    parser.add_argument("--output", type=Path, help="Guardar captura HTML local en vez de servirla")
    args = parser.parse_args()
    if not ACCOUNT.fullmatch(args.account) or not 1024 <= args.port <= 65535:
        parser.error("Cuenta o puerto inválido")
    observations = observe_hosts(args.profile, args.account) if args.observe_hosts else {}
    if args.output:
        args.output.write_text(render(collect(args.profile, args.account), observations), encoding="utf-8")
    else:
        serve(args.profile, args.account, args.port, observations)

if __name__ == "__main__":
    main()

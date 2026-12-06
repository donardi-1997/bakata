#!/usr/bin/env python3
"""Local, read-only Bakatá control plane. No web credentials or deploy actions."""
import argparse
import datetime as dt
import html
import json
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = "donardi-1997/bakata"
GH = "https://github.com/" + REPO
REGION = "us-east-1"
ENVIRONMENTS = (
    ("production", "Producción", "bakata-prod-2gb", ("bakata-dev-2gb", "bakata-prod-2gb"), "https://bakata.store"),
    ("qa", "Pruebas", "bakata-qa-2gb", ("bakata-qa-2gb",), "https://qa.bakata.store"),
)
SHA = re.compile(r"^[0-9a-f]{40}$")
ACCOUNT = re.compile(r"^[0-9]{12}$")
STATUSES = {"success": "Correcto", "failure": "Fallido", "error": "Error", "in_progress": "En ejecución",
            "queued": "En cola", "pending": "Pendiente", "cancelled": "Cancelado", "inactive": "Inactivo",
            "skipped": "Omitido", "running": "Encendida", "stopped": "Detenida", "unknown": "Sin verificar"}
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
        matches = [r for r in rows if r.get("name") in aliases]
        if len(matches) != 1:
            result[key] = {"state": "unknown", "actual": None, "tag": None, "static": None,
                           "note": "Identidad ambigua" if matches else "No encontrada"}
            continue
        row = matches[0]
        tags = {t.get("key"): t.get("value") for t in row.get("tags", [])}
        if tags.get("Project") != "bakata" or row.get("location", {}).get("regionName") != REGION:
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
            "sources": {"aws": False, "github": False, "deployments": False}, "instance_count": None}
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
    return data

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
@media(max-width:760px){.layout{padding:0 16px 30px}.grid{grid-template-columns:1fr}.hero{display:block;padding:22px}.hero .meta{text-align:left;margin-top:14px}.top{align-items:flex-start;flex-direction:column}.card{padding:16px}.head{align-items:flex-start}.btn{min-height:44px}}
"""

def render(data):
    source = data.get("sources", {})
    cards = []
    for key, label, desired, aliases, url in ENVIRONMENTS:
        i = data.get("instances", {}).get(key, {})
        records = [r for r in data.get("deployments", []) if r["environment"] == key]
        record = records[0] if records else {}
        static = "Sí" if i.get("static") is True else "No" if i.get("static") is False else "Sin verificar"
        cards.append(f"""<article class="card"><div class="head"><span class="eyebrow">{esc(label)}</span>{pill(i.get("state","unknown"))}</div>
<h3>{esc(desired)}</h3><p>{esc(url)}</p><dl><dt>Nombre físico AWS</dt><dd>{esc(i.get("actual"))}</dd><dt>Etiqueta AWS Environment</dt><dd>{esc(i.get("tag"))}</dd><dt>IP estática</dt><dd>{static}</dd><dt>Último registro GitHub</dt><dd>{short(record.get("sha"))} · {esc(STATUSES.get(record.get("state"),record.get("state","Sin registro")))}</dd><dt>Commit activo en servidor</dt><dd>Sin verificar</dd></dl>
<div class="buttons"><a class="btn primary" href="{url}/">Abrir sitio ↗</a><a class="btn" href="{url}/wp-admin/">WordPress ↗</a><a class="btn" href="{url}/wp-admin/admin.php?page=bakata-intelligence">Intelligence ↗</a></div>
<div class="note">{esc(i.get("note","Inventario no disponible"))}. El estado Lightsail no confirma salud de la aplicación. Un registro GitHub tampoco confirma el SHA instalado.</div></article>""")
    main = data.get("main")
    rows = "".join(f'<tr><td><a href="{GH}/actions/runs/{r["id"]}">{esc(r["name"])}</a></td><td>{esc(r["kind"])}</td><td>{esc(r["branch"])}</td><td><code>{short(r["sha"])}</code></td><td>{pill(r["state"])}</td><td>{esc(r["time"])}</td></tr>' for r in data.get("runs", []))
    dep_rows = "".join(f'<tr><td>{esc("Producción" if r["environment"]=="production" else "Pruebas")}</td><td><code>{short(r["sha"])}</code></td><td>{pill(r["state"])}</td><td>{esc(r["time"])}</td></tr>' for r in data.get("deployments", []))
    source_html = "".join(f'<span>{esc(label)}: <strong>{"Disponible" if source.get(key) else "No disponible"}</strong></span>' for key,label in (("aws","AWS Lightsail"),("github","GitHub Actions"),("deployments","Registro GitHub")))
    count = data.get("instance_count")
    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"><title>Bakatá Control</title><style>{STYLE}</style></head><body><main class="layout">
<header class="top"><div class="brand">bakatá / control<small>INFRAESTRUCTURA &amp; RELEASES</small></div><nav aria-label="Navegación"><a href="#ambientes">Ambientes</a><a href="#builds">Builds</a><a href="#deploys">Despliegues</a><a href="{GH}/actions">GitHub ↗</a><a href="https://lightsail.aws.amazon.com/">AWS ↗</a></nav></header>
<section class="hero"><div><div class="eyebrow">Centro de operaciones · solo lectura</div><h1>Tu infraestructura, en un lugar.</h1><p>Producción y pruebas · una sola base de código.</p></div><div class="meta">Captura UTC: {esc(data.get("captured"))}<br>main: <code>{short(main)}</code><br>Recarga la página para actualizar</div></section>
<div class="statusrow">{source_html}<span>Instancias en la región: <strong>{esc(count)}</strong></span></div>
<h2 id="ambientes">Ambientes</h2><div class="grid">{''.join(cards)}</div>
<h2 id="builds">Actividad de builds y workflows</h2><p class="subtle">Últimas 30 ejecuciones. CI verde, plan BPR y envío a BQI no son despliegues Lightsail confirmados.</p><div class="tablewrap" tabindex="0" role="region" aria-label="Actividad de workflows"><table><thead><tr><th>Workflow</th><th>Tipo</th><th>Rama</th><th>Commit</th><th>Estado</th><th>UTC</th></tr></thead><tbody>{rows or '<tr><td colspan="6">No hay ejecuciones disponibles.</td></tr>'}</tbody></table></div>
<h2 id="deploys">Registro de despliegues GitHub</h2><p class="subtle">Hasta seis registros recientes de ambientes conocidos. No se incluyen BQI ni recibos manuales sin registro. El estado publicado no prueba el runtime actual.</p><div class="tablewrap" tabindex="0" role="region" aria-label="Historial de despliegues"><table><thead><tr><th>Ambiente</th><th>Commit</th><th>Estado registrado</th><th>UTC</th></tr></thead><tbody>{dep_rows or '<tr><td colspan="4">No hay registros disponibles para estos ambientes.</td></tr>'}</tbody></table></div>
<footer>Bakatá Control · Sin tokens en el navegador · Sin botones de ejecución · Servidor local independiente de WordPress.</footer></main></body></html>"""

def serve(profile, account, port):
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
                    cache["page"] = render(collect(profile, account)).encode("utf-8")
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
    parser.add_argument("--output", type=Path, help="Guardar captura HTML local en vez de servirla")
    args = parser.parse_args()
    if not ACCOUNT.fullmatch(args.account) or not 1024 <= args.port <= 65535:
        parser.error("Cuenta o puerto inválido")
    if args.output:
        args.output.write_text(render(collect(args.profile, args.account)), encoding="utf-8")
    else:
        serve(args.profile, args.account, args.port)

if __name__ == "__main__":
    main()

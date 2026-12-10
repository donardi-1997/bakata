#!/usr/bin/env python3
"""Isolated local sandboxes for Control, Intelligence and PROD rehearsals.

Each sandbox is its own Compose project: independent ports, network, database,
volumes, generated credentials and browser profile. It never touches another
project's containers, and the ``prod`` sandbox is a local rehearsal only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sys

import dev_common as common

ROOT = common.ROOT
COMPOSE = ROOT / "compose.yaml"
OVERLAY = ROOT / "compose.sandbox.yaml"
NAME = re.compile(r"[a-z][a-z0-9-]{1,20}")
INSTANCE = re.compile(r"[a-z0-9][a-z0-9-]{3,15}")
ENVIRONMENTS = {
    "control": {"index": 0, "purpose": "Control portal and storefront"},
    "intelligence": {"index": 1, "purpose": "Intelligence/research fixture"},
    "prod": {"index": 2, "purpose": "Local PROD-like rehearsal (never production)"},
}


def validate_name(name):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError("sandbox name must match [a-z][a-z0-9-]{1,20}")
    if name not in ENVIRONMENTS:
        raise ValueError("unknown sandbox: " + ", ".join(sorted(ENVIRONMENTS)))
    return name


def instance_id(root=None):
    """Stable identity of the effective sandbox root (default: this worktree).

    Hashing the sandbox root, not the process cwd, means an explicit
    BAKATA_SANDBOX_DIR or --root gets its own Compose project and can never
    operate on another checkout's containers.
    """
    override = os.environ.get("BAKATA_SANDBOX_INSTANCE")
    if override is not None:
        if not INSTANCE.fullmatch(override):
            raise ValueError("BAKATA_SANDBOX_INSTANCE must match [a-z0-9][a-z0-9-]{3,15}")
        return override
    seed_path = Path(root) if root is not None else common.sandbox_root()
    seed = str(seed_path.resolve()).replace("\\", "/").lower()
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:6]


def preferred_port_base(root=None):
    digest = hashlib.sha256(instance_id(root).encode("utf-8")).hexdigest()
    return 19000 + int(digest[:8], 16) % 900


def ports(name, root=None, port_checker=None):
    validate_name(name)
    base = preferred_port_base(root) + ENVIRONMENTS[name]["index"] * 10
    checker = port_checker or common.port_free
    for _ in range(200):
        candidate = {
            "WP_PORT": base,
            "MAILPIT_HTTP_PORT": base + 1,
            "MAILPIT_SMTP_PORT": base + 2,
        }
        if all(checker(port) for port in candidate.values()):
            return candidate
        base += 40
    raise RuntimeError("no free sandbox port block found")


def project(name, root=None):
    return f"bakata-sbx-{instance_id(root)}-" + validate_name(name)


def sandbox_dir(name, root=None):
    root = Path(root) if root is not None else common.sandbox_root()
    return root / validate_name(name)


def env_path(name, root=None):
    return sandbox_dir(name, root) / ".env"


def meta_path(name, root=None):
    return sandbox_dir(name, root) / "meta.json"


def browser_profile(name, root=None):
    return sandbox_dir(name, root) / "browser"


def generated_env(name, root=None):
    validate_name(name)
    allocated = ports(name, root)
    directory = sandbox_dir(name, root)
    return {
        "COMPOSE_PROJECT_NAME": project(name, root),
        "BAKATA_SANDBOX_NAME": name,
        "BAKATA_SANDBOX_INSTANCE": instance_id(root),
        "BAKATA_WORKTREE": str(ROOT.resolve()),
        "WP_PORT": str(allocated["WP_PORT"]),
        "WP_URL": f"http://localhost:{allocated['WP_PORT']}",
        "WP_TITLE": f"Bakata {name} sandbox",
        "WP_ADMIN_USER": f"bakata_{name}",
        "WP_ADMIN_EMAIL": f"{name}@example.test",
        "WP_ADMIN_PASSWORD": secrets.token_urlsafe(24),
        "DB_NAME": f"bakata_{name}",
        "DB_USER": f"bakata_{name}",
        "DB_PASSWORD": secrets.token_urlsafe(24),
        "DB_ROOT_PASSWORD": secrets.token_urlsafe(24),
        "MAILPIT_HTTP_PORT": str(allocated["MAILPIT_HTTP_PORT"]),
        "MAILPIT_SMTP_PORT": str(allocated["MAILPIT_SMTP_PORT"]),
        "BAKATA_BROWSER_PROFILE": str(browser_profile(name, root).resolve()),
    }


def init(name, root=None, force=False):
    validate_name(name)
    path = env_path(name, root)
    if path.exists() and not force:
        return load(name, root), json.loads(meta_path(name, root).read_text(encoding="utf-8"))
    values = generated_env(name, root)
    browser_profile(name, root).mkdir(parents=True, exist_ok=True)
    common.write_env_file(
        path, values,
        header=f"Local {name} sandbox credentials. Generated; ignored by git. Do not reuse outside localhost.",
    )
    meta = {
        "name": name,
        "purpose": ENVIRONMENTS[name]["purpose"],
        "project": project(name, root),
        "instance": instance_id(root),
        "created_at": common.utc_now(),
        "url": values["WP_URL"],
        "admin_url": values["WP_URL"] + "/wp-admin/",
        "ports": {key: int(values[key]) for key in
                  ("WP_PORT", "MAILPIT_HTTP_PORT", "MAILPIT_SMTP_PORT")},
        "mailpit_http": f"http://localhost:{values['MAILPIT_HTTP_PORT']}",
        "mailpit_smtp": f"localhost:{values['MAILPIT_SMTP_PORT']}",
        "browser_profile": values["BAKATA_BROWSER_PROFILE"],
        "compose_files": [str(COMPOSE.relative_to(ROOT)), str(OVERLAY.relative_to(ROOT))],
        "local_only": True,
    }
    common.write_json(meta_path(name, root), meta)
    return values, meta


def load(name, root=None):
    path = env_path(name, root)
    if not path.exists():
        raise FileNotFoundError(
            f"sandbox '{name}' is not initialized; run: python scripts/dev_sandbox.py init {name}"
        )
    values = common.read_env_file(path)
    if values.get("COMPOSE_PROJECT_NAME") != project(name, root):
        raise ValueError(f"sandbox '{name}' has an unexpected Compose project name")
    recorded = values.get("BAKATA_WORKTREE")
    if recorded and Path(recorded).resolve() != ROOT.resolve():
        raise ValueError(f"sandbox '{name}' belongs to another worktree: {recorded}")
    return values


def compose_argv(name, args, mail=False, root=None):
    load(name, root)
    argv = [
        "docker", "compose",
        "--project-name", project(name, root),
        "--env-file", str(env_path(name, root)),
        "-f", str(COMPOSE),
        "-f", str(OVERLAY),
    ]
    if mail:
        argv += ["--profile", "mail"]
    return argv + list(args)


def run(argv, timeout=900):
    print("+ " + " ".join(argv), flush=True)
    result = common.run_capture(argv, timeout=timeout)
    if result["stdout"]:
        print(result["stdout"])
    if result["stderr"]:
        print(result["stderr"], file=sys.stderr)
    return result["returncode"]


def up(name, services=(), mail=False, wait=True, root=None):
    args = ["up", "-d"]
    if wait:
        args += ["--wait", "--wait-timeout", "300"]
    args += list(services)
    return run(compose_argv(name, args, mail, root), timeout=900)


PROVISION = r"""
set -eu
: "${WP_VERSION:?}"; : "${WC_VERSION:?}"
if ! wp core is-installed; then
  wp core install --url="$WP_URL" --title="$WP_TITLE" --admin_user="$WP_ADMIN_USER" \
    --admin_password="$WP_ADMIN_PASSWORD" --admin_email="$WP_ADMIN_EMAIL" --skip-email
  wp option update timezone_string America/Bogota
  wp option update blogdescription "Descubre soluciones para tu día a día"
  wp rewrite structure "/%postname%/"
  wp option update woocommerce_currency COP
  wp option update woocommerce_default_country CO
fi
actual_wp="$(wp core version)"
[ "$actual_wp" = "$WP_VERSION" ] || { echo "WordPress mismatch: $actual_wp != $WP_VERSION" >&2; exit 1; }
if ! wp plugin is-installed woocommerce; then wp plugin install woocommerce --version="$WC_VERSION"; fi
actual_wc="$(wp plugin get woocommerce --field=version)"
[ "$actual_wc" = "$WC_VERSION" ] || { echo "WooCommerce mismatch: $actual_wc != $WC_VERSION" >&2; exit 1; }
wp plugin activate woocommerce bakata-core
wp theme activate bakata
wp rewrite flush
wp plugin list
printf "\nSandbox ready: %s\n" "$WP_URL"
"""


def bootstrap(name, root=None):
    args = ["--profile", "tools", "run", "--rm", "-T", "cli", "sh", "-eu", "-c", PROVISION]
    return run(compose_argv(name, args, root=root), timeout=900)


def down(name, volumes=False, root=None):
    args = ["down"] + (["--volumes"] if volumes else [])
    return run(compose_argv(name, args, mail=True, root=root), timeout=300)


def reset(name, root=None, bootstrap_after=False):
    code = down(name, volumes=True, root=root)
    if code:
        return code
    code = up(name, mail=True, wait=True, root=root)
    if code or not bootstrap_after:
        return code
    return bootstrap(name, root=root)


def parse_ps(text):
    text = (text or "").strip()
    if not text:
        return []
    try:
        payload = json.loads(text)
    except ValueError:
        rows = []
        for line in text.splitlines():
            line = line.strip()
            if line:
                rows.append(json.loads(line))
        payload = rows
    if isinstance(payload, dict):
        payload = [payload]
    if not isinstance(payload, list):
        raise ValueError("unexpected docker compose ps payload")
    normalized = []
    for row in payload:
        if not isinstance(row, dict):
            continue
        publishers = row.get("Publishers") or row.get("publishers") or []
        exposed = []
        for publisher in publishers if isinstance(publishers, list) else []:
            if isinstance(publisher, dict) and publisher.get("PublishedPort"):
                exposed.append({
                    "url": publisher.get("URL", "127.0.0.1"),
                    "published": publisher["PublishedPort"],
                    "target": publisher.get("TargetPort"),
                })
        normalized.append({
            "service": row.get("Service") or row.get("service") or "?",
            "name": row.get("Name") or row.get("name") or "?",
            "state": row.get("State") or row.get("state") or "?",
            "health": row.get("Health") or row.get("health") or "",
            "ports": exposed,
        })
    return normalized


def status(name, root=None, as_json=False):
    values = load(name, root)
    result = common.run_capture(
        compose_argv(name, ["ps", "--format", "json"], root=root), timeout=120,
    )
    rows = parse_ps(result["stdout"]) if result["returncode"] == 0 else []
    payload = {
        "sandbox": name,
        "project": project(name, root),
        "url": values.get("WP_URL"),
        "mailpit": f"http://localhost:{values.get('MAILPIT_HTTP_PORT')}",
        "browser_profile": values.get("BAKATA_BROWSER_PROFILE"),
        "services": rows,
        "error": None if result["returncode"] == 0 else result["stderr"],
    }
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(f"{name}: {payload['url']}  (project {payload['project']})")
        if payload["mailpit"]:
            print(f"  mailpit: {payload['mailpit']}")
        for row in rows:
            ports = ", ".join(str(port["published"]) for port in row["ports"])
            print(f"  {row['service']:<12} {row['state']:<10} {row['health']:<10} {ports}")
        if payload["error"]:
            print(f"  error: {payload['error']}", file=sys.stderr)
    return 0 if result["returncode"] == 0 else result["returncode"]


def env_exports(name, shell, root=None):
    values = load(name, root)
    exports = {
        "BAKATA_SANDBOX": name,
        "BAKATA_SANDBOX_PROJECT": values["COMPOSE_PROJECT_NAME"],
        "BAKATA_QA_BASE_URL": values["WP_URL"] + "/",
        "BAKATA_BROWSER_PROFILE": values.get("BAKATA_BROWSER_PROFILE", ""),
        "MAILPIT_HTTP_URL": f"http://localhost:{values.get('MAILPIT_HTTP_PORT')}",
        "MAILPIT_SMTP_URL": f"localhost:{values.get('MAILPIT_SMTP_PORT')}",
    }
    common.print_env_exports(exports, shell)


def list_sandboxes(root=None):
    root = Path(root) if root is not None else common.sandbox_root()
    rows = []
    if not root.exists():
        return rows
    for directory in sorted(root.iterdir()):
        if not directory.is_dir() or not (directory / ".env").exists():
            continue
        try:
            meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
        rows.append({
            "sandbox": directory.name,
            "project": meta.get("project"),
            "url": meta.get("url"),
            "created_at": meta.get("created_at"),
        })
    return rows


def parse_worktrees(text):
    entries = []
    current = None
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            if current:
                entries.append(current)
                current = None
            continue
        key, _, value = line.partition(" ")
        if key == "worktree":
            if current:
                entries.append(current)
            current = {"path": value}
        elif current is not None:
            if key == "HEAD":
                current["head"] = value
            elif key == "branch":
                current["branch"] = value.removeprefix("refs/heads/")
            elif key == "detached":
                current["detached"] = True
            elif key in ("locked", "prunable"):
                current[key] = True
                if value:
                    current[key + "_reason"] = value
            elif key == "bare":
                current["bare"] = True
    if current:
        entries.append(current)
    return entries


def instances():
    """Read-only inventory of every worktree on this checkout and its sandboxes."""
    result = common.run_capture(["git", "worktree", "list", "--porcelain"], timeout=60)
    if result["returncode"] != 0:
        raise OSError(result["stderr"] or "git worktree list failed")
    rows = []
    for entry in parse_worktrees(result["stdout"]):
        path = Path(entry["path"])
        sandbox_root = path / ".sandbox"
        rows.append({
            "path": str(path),
            "branch": entry.get("branch") or "detached",
            "head": entry.get("head"),
            "instance": instance_id(path / ".sandbox"),
            "sandboxes": sorted(
                directory.name for directory in sandbox_root.iterdir()
                if directory.is_dir() and (directory / ".env").exists()
            ) if sandbox_root.is_dir() else [],
        })
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="sandbox root (default: .sandbox)")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("list", help="list initialized sandboxes")
    instances_parser = subparsers.add_parser(
        "instances", help="read-only inventory of worktrees and their sandboxes")
    instances_parser.add_argument("--json", action="store_true")
    init_parser = subparsers.add_parser("init", help="generate isolated credentials and metadata")
    init_parser.add_argument("name", choices=sorted(ENVIRONMENTS))
    init_parser.add_argument("--force", action="store_true", help="regenerate credentials")
    up_parser = subparsers.add_parser("up", help="start a sandbox")
    up_parser.add_argument("name", choices=sorted(ENVIRONMENTS))
    up_parser.add_argument("--mail", action="store_true", help="also start Mailpit")
    up_parser.add_argument("--no-wait", action="store_true")
    up_parser.add_argument("--service", action="append", default=[])
    bootstrap_parser = subparsers.add_parser("bootstrap", help="install WordPress/WooCommerce in a sandbox")
    bootstrap_parser.add_argument("name", choices=sorted(ENVIRONMENTS))
    down_parser = subparsers.add_parser("down", help="stop only this sandbox project")
    down_parser.add_argument("name", choices=sorted(ENVIRONMENTS))
    down_parser.add_argument("--volumes", action="store_true", help="destroy sandbox data")
    reset_parser = subparsers.add_parser("reset", help="recreate a sandbox from scratch")
    reset_parser.add_argument("name", choices=sorted(ENVIRONMENTS))
    reset_parser.add_argument("--bootstrap", action="store_true")
    status_parser = subparsers.add_parser("status", help="show sandbox services")
    status_parser.add_argument("name", choices=sorted(ENVIRONMENTS))
    status_parser.add_argument("--json", action="store_true")
    logs_parser = subparsers.add_parser("logs", help="show sandbox logs")
    logs_parser.add_argument("name", choices=sorted(ENVIRONMENTS))
    logs_parser.add_argument("--tail", type=int, default=100)
    logs_parser.add_argument("--service")
    env_parser = subparsers.add_parser("env", help="print shell exports for QA")
    env_parser.add_argument("name", choices=sorted(ENVIRONMENTS))
    env_parser.add_argument("--shell", choices=("powershell", "bash", "json"), default="powershell")
    browser_parser = subparsers.add_parser("browser", help="prepare an isolated browser profile")
    browser_parser.add_argument("name", choices=sorted(ENVIRONMENTS))
    config_parser = subparsers.add_parser("config", help="validate the rendered Compose configuration")
    config_parser.add_argument("name", choices=sorted(ENVIRONMENTS))
    config_parser.add_argument("--mail", action="store_true")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    try:
        if args.command == "instances":
            rows = instances()
            if args.json:
                print(json.dumps(rows, indent=2, sort_keys=True))
            else:
                for row in rows:
                    owned = ",".join(row["sandboxes"]) or "-"
                    print(f"{row['instance']}  {row['branch']:<42} {owned:<24} {row['path']}")
            return 0
        if args.command == "list":
            print(json.dumps(list_sandboxes(args.root), indent=2, sort_keys=True))
            return 0
        if args.command == "init":
            values, meta = init(args.name, args.root, force=args.force)
            print(json.dumps(meta, indent=2, sort_keys=True))
            print(f"credentials: {env_path(args.name, args.root)}")
            return 0
        if args.command == "up":
            return up(args.name, args.service, args.mail, not args.no_wait, args.root)
        if args.command == "bootstrap":
            return bootstrap(args.name, args.root)
        if args.command == "down":
            return down(args.name, args.volumes, args.root)
        if args.command == "reset":
            return reset(args.name, args.root, args.bootstrap)
        if args.command == "status":
            return status(args.name, args.root, args.json)
        if args.command == "logs":
            argv_logs = ["logs", "--tail", str(args.tail)]
            if args.service:
                argv_logs.append(args.service)
            return run(compose_argv(args.name, argv_logs, mail=True, root=args.root), timeout=120)
        if args.command == "env":
            env_exports(args.name, args.shell, args.root)
            return 0
        if args.command == "browser":
            profile = browser_profile(args.name, args.root)
            profile.mkdir(parents=True, exist_ok=True)
            common.print_env_exports({
                "BAKATA_BROWSER_PROFILE": str(profile.resolve()),
                "BAKATA_QA_BASE_URL": load(args.name, args.root)["WP_URL"] + "/",
            }, "powershell")
            return 0
        if args.command == "config":
            return run(compose_argv(args.name, ["config", "--quiet"], args.mail, args.root), timeout=120)
    except (OSError, ValueError) as exc:
        print(f"sandbox command failed: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())

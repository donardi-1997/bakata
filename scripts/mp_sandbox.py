#!/usr/bin/env python3
"""Manage the isolated local Mercado Pago Checkout Pro sandbox.

The sandbox is localhost-only and never deploys anywhere. It verifies the
official Mercado Pago and WooCommerce archives by SHA-256, keeps generated
local credentials in a gitignored .env, and exposes WordPress only on
127.0.0.1 so the operator can complete Mercado Pago's native account linking
in their own browser.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SANDBOX = ROOT / "infra" / "mp-sandbox"
ENV_PATH = SANDBOX / ".env"
FIXTURES = SANDBOX / "fixtures"
COMPOSE = SANDBOX / "compose.yaml"
PINNED = {
    "mercadopago": "07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989",
    "woocommerce": "1502600c738840f7f9ebfa2f11e1aaff087221a5fc5a2006c51be2d874ae2a09",
}
DEFAULTS = {
    "MP_WP_PORT": "8091",
    "WP_TITLE": "Bakata MP sandbox",
    "WP_ADMIN_USER": "bakata_mp",
    "WP_ADMIN_EMAIL": "mp-sandbox@example.test",
    "DB_NAME": "bakata_mp",
    "DB_USER": "bakata_mp",
    "BAKATA_MP_EXPECTED_SELLER_ID": "",
    "BAKATA_MP_SANDBOX_REFUNDS": "0",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_archive(path: Path, kind: str) -> str:
    if kind not in PINNED:
        raise ValueError(f"unknown archive kind: {kind}")
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"{kind} archive not found: {path}")
    actual = sha256(path)
    if actual != PINNED[kind]:
        raise ValueError(
            f"{kind} archive SHA-256 mismatch: expected {PINNED[kind]}, got {actual}"
        )
    return actual


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.3)
        return probe.connect_ex(("127.0.0.1", port)) != 0


def free_port(start: int = 8091, attempts: int = 50) -> int:
    for port in range(start, start + attempts):
        if port_free(port):
            return port
    raise RuntimeError("no free localhost port found for the MP sandbox")


def read_env(path: Path = ENV_PATH) -> dict[str, str]:
    values: dict[str, str] = {}
    if not Path(path).is_file():
        return values
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def generated_env(port: int | None = None) -> dict[str, str]:
    port = port or free_port()
    values = dict(DEFAULTS)
    values.update({
        "MP_WP_PORT": str(port),
        "WP_URL": f"http://localhost:{port}",
        "WP_ADMIN_PASSWORD": secrets.token_urlsafe(24),
        "DB_PASSWORD": secrets.token_urlsafe(24),
        "DB_ROOT_PASSWORD": secrets.token_urlsafe(24),
    })
    return values


def write_env(values: dict[str, str], path: Path = ENV_PATH) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Generated local Mercado Pago sandbox credentials. Never commit.",
        *[f"{key}={value}" for key, value in values.items()],
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


def ensure_env(force: bool = False) -> tuple[dict[str, str], Path]:
    if ENV_PATH.is_file() and not force:
        values = read_env()
        if values.get("MP_WP_PORT") and values.get("WP_URL"):
            return values, ENV_PATH
    values = generated_env()
    write_env(values)
    return values, ENV_PATH


def ensure_fixtures(mp_zip: Path, woo_zip: Path) -> dict[str, str]:
    verify_archive(mp_zip, "mercadopago")
    verify_archive(woo_zip, "woocommerce")
    FIXTURES.mkdir(parents=True, exist_ok=True)
    targets = {
        "mercadopago.zip": Path(mp_zip),
        "woocommerce.zip": Path(woo_zip),
    }
    result = {}
    for name, source in targets.items():
        target = FIXTURES / name
        if not target.is_file() or sha256(target) != sha256(source):
            target.write_bytes(Path(source).read_bytes())
        result[name] = sha256(target)
    return result


def compose(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    command = [
        "docker", "compose",
        "--project-directory", str(SANDBOX),
        "--env-file", str(ENV_PATH),
        "-f", str(COMPOSE),
        *args,
    ]
    return subprocess.run(command, cwd=SANDBOX, check=check)


def compose_output(*args: str) -> str:
    result = subprocess.run(
        [
            "docker", "compose",
            "--project-directory", str(SANDBOX),
            "--env-file", str(ENV_PATH),
            "-f", str(COMPOSE),
            *args,
        ],
        cwd=SANDBOX, check=True, capture_output=True, text=True,
    )
    return result.stdout.strip()


def urls(values: dict[str, str]) -> dict[str, str]:
    base = values["WP_URL"]
    return {
        "store": base + "/",
        "shop": base + "/shop/",
        "checkout": base + "/checkout/",
        "checkout_classic": base + "/checkout-clasico/",
        "admin": base + "/wp-admin/",
        "mp_settings": base + "/wp-admin/admin.php?page=mercadopago-settings",
    }


def cmd_up(args: argparse.Namespace) -> int:
    if not COMPOSE.is_file():
        raise FileNotFoundError(COMPOSE)
    values, _ = ensure_env(force=args.regenerate)
    fixtures = ensure_fixtures(Path(args.mp_zip), Path(args.woo_zip))
    print(json.dumps({"fixtures_sha256": fixtures, "sandbox": str(SANDBOX)}, indent=2))
    compose("up", "-d", "--wait", "db", "wordpress")
    compose("--profile", "tools", "run", "--rm", "cli", "bash", "/bootstrap.sh")
    print(json.dumps(urls(values), indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    values = read_env()
    if not values:
        print("sandbox not initialized; run: python scripts/mp_sandbox.py up", file=sys.stderr)
        return 2
    print(compose_output("ps"))
    if args.quiet:
        return 0
    result = compose(
        "--profile", "tools", "run", "--rm", "cli", "wp", "mp-sandbox-status",
        check=False,
    )
    print(json.dumps(urls(values), indent=2))
    return result.returncode


def cmd_verify_seller(args: argparse.Namespace) -> int:
    return compose(
        "--profile", "tools", "run", "--rm", "cli", "wp", "mp-sandbox-verify-seller",
        check=False,
    ).returncode


def cmd_verify_order(args: argparse.Namespace) -> int:
    if args.self_test:
        command = ["--self-test"]
    elif args.order_id:
        command = [str(args.order_id)]
        if args.sync:
            command.append("--sync")
    else:
        print("error: pass an order id or --self-test", file=sys.stderr)
        return 2
    return compose(
        "exec", "-T", "wordpress", "php", "/tools/verify-order.php", *command,
        check=False,
    ).returncode


def cmd_logs(args: argparse.Namespace) -> int:
    return compose("logs", "--tail", str(args.tail), "wordpress", check=False).returncode


def cmd_down(args: argparse.Namespace) -> int:
    if not ENV_PATH.is_file():
        print("sandbox not initialized", file=sys.stderr)
        return 2
    command = ["down", "--remove-orphans"]
    if args.volumes:
        command.append("--volumes")
    return compose(*command, check=False).returncode


def cmd_reset(args: argparse.Namespace) -> int:
    if ENV_PATH.is_file():
        compose("down", "--remove-orphans", "--volumes", check=False)
    return cmd_up(args)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    up = sub.add_parser("up", help="create/start the sandbox and provision WordPress")
    up.add_argument("--mp-zip", required=True, help="official woocommerce-mercadopago 8.11.0 ZIP")
    up.add_argument("--woo-zip", required=True, help="official WooCommerce 11.3.1 ZIP")
    up.add_argument("--regenerate", action="store_true", help="regenerate local .env credentials")
    up.set_defaults(func=cmd_up)

    status = sub.add_parser("status", help="show containers, URLs and sandbox identity")
    status.add_argument("--quiet", action="store_true", help="skip the WordPress status query")
    status.set_defaults(func=cmd_status)

    verify = sub.add_parser("verify-seller", help="verify the linked seller is a test user")
    verify.set_defaults(func=cmd_verify_seller)

    verify_order = sub.add_parser(
        "verify-order", help="compare a sandbox order with the canonical Mercado Pago payment")
    verify_order.add_argument("order_id", nargs="?", type=int)
    verify_order.add_argument("--sync", action="store_true", help="run the plugin's native order sync first")
    verify_order.add_argument("--self-test", action="store_true", help="run the offline comparison fixtures")
    verify_order.set_defaults(func=cmd_verify_order)

    logs = sub.add_parser("logs", help="show WordPress logs")
    logs.add_argument("--tail", type=int, default=200)
    logs.set_defaults(func=cmd_logs)

    down = sub.add_parser("down", help="stop the sandbox")
    down.add_argument("--volumes", action="store_true", help="also delete sandbox volumes")
    down.set_defaults(func=cmd_down)

    reset = sub.add_parser("reset", help="destroy volumes and provision a fresh sandbox")
    reset.add_argument("--mp-zip", required=True)
    reset.add_argument("--woo-zip", required=True)
    reset.add_argument("--regenerate", action="store_true")
    reset.set_defaults(func=cmd_reset)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (FileNotFoundError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

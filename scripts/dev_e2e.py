#!/usr/bin/env python3
"""Reusable local E2E scenarios for Control, Intelligence, WooCommerce and Customer Service.

Scenarios mirror the browser suites already required by Full CI, but run
against an isolated local sandbox with its own URL, browser profile and
evidence directory. They never touch production data and never start or stop
another agent's Compose project.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import sys
import time

import dev_common as common
import dev_sandbox
import dev_slot

SCENARIOS = ("catalog", "analytics", "commerce", "account", "recovery", "scheduler",
             "http-block", "release-recovery", "runtime-rehearsal", "control-portal",
             "intelligence", "customer-service", "provider-failures",
             "commercial-contracts")
SANDBOX_SCENARIOS = frozenset({"catalog", "analytics", "commerce", "account", "recovery",
                               "scheduler", "http-block"})
OFFLINE_SCENARIOS = frozenset({"release-recovery", "runtime-rehearsal", "control-portal",
                              "intelligence", "customer-service", "provider-failures",
                              "commercial-contracts"})
PHP_IMAGE = "php@sha256:a59cecda6bd7ba9b117d3f1047963fdd6e04f8a87012401831ef3caf44324f9a"
COMMERCIAL_PHP_TESTS = (
    "scripts/test-inventory-import-offline.php",
    "scripts/test-inventory-preview.php",
    "scripts/test-webhook-receipts.php",
    "scripts/test-mp-webhook-runtime.php",
    "scripts/test-mp-preference-recovery.php",
    "scripts/test-payment-preview.php",
    "scripts/test-order-preview.php",
    "scripts/test-bakata-mp-admin-guard.php",
    "scripts/test-analytics-commerce-privacy.php",
    "scripts/test-bcc-logistics-marketing-metrics.php",
    "scripts/test-bcc-order-lookup.php",
    "scripts/test-bcc-journey.php",
)


@dataclass
class Step:
    name: str
    kind: str
    args: list = field(default_factory=list)
    script: str = ""
    env: dict = field(default_factory=dict)


def _require_sandbox(sandbox, root=None):
    if not sandbox:
        raise ValueError("this scenario needs --sandbox control|intelligence|prod")
    return dev_sandbox.load(sandbox, root)


def _store_cleanup():
    return Step("reset synthetic store data", "wp-shell", [
        "wp post delete $(wp post list --post_type=product --post_status=any --format=ids) --force || true; "
        "wp post delete $(wp post list --post_type=shop_coupon --post_status=any --format=ids) --force || true; "
        "for id in $(wp term list product_cat --field=term_id --format=ids); do wp term delete product_cat $id || true; done; "
        "for id in $(wp term list product_tag --field=term_id --format=ids); do wp term delete product_tag $id || true; done; "
        "wp cache flush",
    ])


def plan_scenario(name, sandbox=None, root=None):
    """Return the ordered steps for a scenario without running anything."""
    if name not in SCENARIOS:
        raise ValueError("unknown scenario: " + name)
    if name == "intelligence":
        return [
            Step("intelligence acquisition", "node", ["--test", "qa/intelligence-acquisition.test.mjs"]),
            Step("dropify visible export", "node", ["qa/dropify-visible-export.mjs"]),
        ]
    if name == "control-portal":
        return [
            Step("Control portal inventory UI", "node", ["qa/ops-control-portal.mjs"]),
        ]
    if name == "customer-service":
        return [
            Step("WhatsApp foundation", "php", ["scripts/test-whatsapp-foundation.php"]),
        ]
    if name == "provider-failures":
        return [
            Step("Dynamo conditional-write failure mutations", "tool-python",
                 ["scripts/test-research-pair-dynamo-mutations.py"]),
        ]
    if name == "commercial-contracts":
        return [
            Step(Path(script).stem, "php-docker", [script])
            for script in COMMERCIAL_PHP_TESTS
        ]
    if name == "release-recovery":
        return [
            Step("release identity, install, rollback and recovery", "wsl-python",
                 ["scripts/test_bakata_prod_release_executor.py"]),
            Step("composite runtime startup contract", "tool-python",
                 ["scripts/test_bci_composite_runtime.py"]),
        ]
    if name == "runtime-rehearsal":
        return [
            Step("WP/MariaDB migration and recovery rehearsal", "wsl-python",
                 ["scripts/test_runtime_wp_db_rehearsal.py"],
                 env={"BAKATA_WP_DB_REHEARSAL": "1"}),
        ]
    _require_sandbox(sandbox, root)
    if name == "catalog":
        return [
            Step("public storefront", "wp", ["option", "update", "woocommerce_coming_soon", "no"]),
            _store_cleanup(),
            Step("empty catalog baseline", "npm", ["--prefix", "qa", "run", "empty"]),
            Step("footer fixture", "wp-eval", script="scripts/footer-fixtures-ci.php"),
            Step("catalog fixture", "wp-eval", script="scripts/catalog-fixtures-ci.php"),
            Step("homepage and catalog presentation", "npm", ["--prefix", "qa", "test"]),
            Step("performance and SEO", "node", ["qa/performance-seo.mjs"]),
        ]
    if name == "analytics":
        return [
            Step("analytics fixture", "wp-eval", script="scripts/analytics-fixtures-ci.php"),
            Step("analytics privacy E2E", "node", ["qa/analytics-privacy.mjs"]),
        ]
    if name == "recovery":
        return [
            Step("HPOS migration, rollback and DB restore", "wp-script",
                 script="scripts/recovery-hpos-rollback.sh"),
        ]
    if name == "scheduler":
        return [
            Step("Action Scheduler execution probe", "wp-script",
                 script="scripts/scheduler-action-probe.sh"),
        ]
    if name == "http-block":
        return [
            Step("Real WordPress block_request probe", "wp-script",
                 script="scripts/wp-http-block-probe.sh"),
        ]
    if name == "commerce":
        return [
            Step("public storefront", "wp", ["option", "update", "woocommerce_coming_soon", "no"]),
            _store_cleanup(),
            Step("footer fixture", "wp-eval", script="scripts/footer-fixtures-ci.php"),
            Step("cart fixture", "wp-eval", script="scripts/cart-fixtures-ci.php"),
            Step("cart quantities, coupon and removal", "node", ["qa/cart.mjs"]),
            Step("checkout fixture", "wp-eval", script="scripts/checkout-fixtures-ci.php"),
            Step("checkout accessibility", "node", ["qa/checkout-accessibility.mjs"]),
            Step("funnel fixture", "wp-eval", script="scripts/funnel-fixtures-ci.php"),
            Step("full funnel sale", "node", ["qa/funnel-e2e.mjs"]),
            Step("verify funnel order", "funnel-verify", script="scripts/funnel-order-verify.php"),
        ]
    return [
        Step("public storefront", "wp", ["option", "update", "woocommerce_coming_soon", "no"]),
        _store_cleanup(),
        Step("footer fixture", "wp-eval", script="scripts/footer-fixtures-ci.php"),
        Step("shop fixture", "wp-eval", script="scripts/shop-fixtures-ci.php"),
        Step("shop filters and pagination", "node", ["qa/shop.mjs"]),
        Step("product fixture", "wp-eval", script="scripts/product-fixtures-ci.php"),
        Step("product detail", "node", ["qa/product.mjs"]),
        Step("product validation", "node", ["qa/product-validation.mjs"]),
        Step("product reload", "node", ["qa/product-reload.mjs"]),
        Step("account fixture", "account-fixture", script="scripts/account-fixtures-ci.php"),
        Step("customer account and order isolation", "node", ["qa/account.mjs"]),
    ]


def qa_environment(values, run_id, base=None):
    environment = dict(base or {})
    environment["BAKATA_QA_RUN_ID"] = run_id
    environment["PLAYWRIGHT_BROWSERS_PATH"] = environment.get("PLAYWRIGHT_BROWSERS_PATH") \
        or str(common.cache_root() / "playwright")
    if values:
        environment["BAKATA_CI_FIXTURES"] = "1"
        environment["BAKATA_QA_BASE_URL"] = values["WP_URL"] + "/"
    return environment


def safe_step_name(name):
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name or "").strip("-") or "step"


def parse_account_output(output):
    values = {}
    for line in (output or "").splitlines():
        key, separator, value = line.strip().partition("=")
        if separator and key in {"BAKATA_CI_OWN_ORDER", "BAKATA_CI_OTHER_ORDER"} and value.isdigit():
            values[key] = value
    return values


FONT_FILES = ("inter.woff2", "inter-italic.woff2", "plus-jakarta-sans.woff2")


def fonts_ready(fonts_dir):
    return all((Path(fonts_dir) / name).is_file() for name in FONT_FILES)


def bash_executable():
    if os.name == "nt":
        candidate = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return common.which("bash")


def to_wsl_path(path):
    """Convert a Windows drive path to its WSL /mnt equivalent."""
    resolved = Path(path).resolve()
    if os.name != "nt":
        return str(resolved)
    posix = resolved.as_posix()
    drive = resolved.drive.rstrip(":")
    if not drive or len(drive) != 1:
        return posix
    return "/mnt/" + drive.lower() + posix[len(resolved.drive):]


def ensure_fonts(root=common.ROOT):
    """Provision the gitignored theme fonts needed by browser suites."""
    fonts = Path(root) / "wp-content/themes/bakata/assets/fonts"
    if fonts_ready(fonts):
        return {"status": "already-present", "path": str(fonts)}
    bash = bash_executable()
    if not bash:
        raise RuntimeError(
            "theme fonts are missing and no bash was found; run scripts/install-fonts.sh")
    result = common.run_capture([bash, "scripts/install-fonts.sh"], timeout=300)
    if result["returncode"] != 0 or not fonts_ready(fonts):
        raise RuntimeError(
            "could not provision theme fonts: " + common.first_line(result["stderr"] or result["stdout"], 300))
    return {"status": "installed", "path": str(fonts)}


def php_eval_payload(script):
    lines = Path(script).read_text(encoding="utf-8").splitlines()
    return "\n".join(lines[1:])


def _compose_wp(sandbox, args, root, env=None):
    argv = dev_sandbox.compose_argv(
        sandbox, ["--profile", "tools", "run", "--rm", "-T"], root=root,
    )
    for key, value in (env or {}).items():
        argv += ["-e", f"{key}={value}"]
    return argv + ["cli", "wp"] + list(args)


def step_command(step, sandbox, values, context, root=None):
    """Build (argv, env, cwd) for a step at execution time."""
    qa_env = qa_environment(values, context["run_id"])
    for key in ("BAKATA_CI_OWN_ORDER", "BAKATA_CI_OTHER_ORDER", "BAKATA_CI_ACCOUNT_PASSWORD"):
        if key in context:
            qa_env[key] = context[key]
    if step.kind in {"node", "npm", "php"}:
        executable = common.which(step.kind) or step.kind
        command = [executable] + list(step.args)
        environment = dict(qa_env)
        environment.update(step.env)
        return command, environment, common.ROOT
    if step.kind == "wp":
        return _compose_wp(sandbox, step.args, root, step.env), {}, common.ROOT
    if step.kind == "wp-shell":
        argv = dev_sandbox.compose_argv(
            sandbox, ["--profile", "tools", "run", "--rm", "-T", "cli", "sh", "-c", step.args[0]],
            root=root,
        )
        return argv, {}, common.ROOT
    if step.kind == "wp-eval":
        php = common.which("php")
        if php:
            lint = common.run_capture([php, "-l", step.script], timeout=60)
            if lint["returncode"] != 0:
                raise RuntimeError(f"PHP lint failed for {step.script}: {lint['stdout']} {lint['stderr']}")
        payload = php_eval_payload(step.script)
        env = {"BAKATA_CI_FIXTURES": "1", **step.env}
        return _compose_wp(sandbox, ["eval", payload], root, env), {}, common.ROOT
    if step.kind == "account-fixture":
        password = secrets.token_hex(24)
        context["BAKATA_CI_ACCOUNT_PASSWORD"] = password
        env = {"BAKATA_CI_FIXTURES": "1", "BAKATA_CI_ACCOUNT_PASSWORD": password}
        return _compose_wp(sandbox, ["eval", php_eval_payload(step.script)], root, env), {}, common.ROOT
    if step.kind == "funnel-verify":
        report = common.ROOT / "qa" / "reports" / "funnel-e2e.json"
        order_id = ""
        try:
            order_id = str(json.loads(report.read_text(encoding="utf-8")).get("orderId", ""))
        except (OSError, ValueError):
            order_id = ""
        if not order_id:
            raise RuntimeError("funnel report has no orderId; run the funnel step first")
        env = {"BAKATA_CI_FIXTURES": "1", "FUNNEL_ORDER_ID": order_id}
        return _compose_wp(sandbox, ["eval", php_eval_payload(step.script)], root, env), {}, common.ROOT
    if step.kind == "wp-script":
        script = Path(step.script).read_text(encoding="utf-8")
        run_args = ["--profile", "tools", "run", "--rm", "-T"]
        for key, value in {"BAKATA_CI_FIXTURES": "1", **step.env}.items():
            run_args += ["-e", f"{key}={value}"]
        argv = dev_sandbox.compose_argv(
            sandbox, run_args + ["cli", "sh", "-eu", "-c", script], root=root,
        )
        return argv, {}, common.ROOT
    if step.kind in {"tool-python", "wsl-python"}:
        if step.kind == "wsl-python" and os.name == "nt" and common.which("wsl"):
            assignments = " ".join(
                f"{key}={shlex.quote(str(value))}"
                for key, value in {"PYTHONPATH": "services/intelligence", **step.env}.items()
            )
            inner = (
                "cd " + shlex.quote(to_wsl_path(common.ROOT))
                + f" && {assignments} python3 "
                + " ".join(shlex.quote(str(argument)) for argument in step.args)
            )
            return ["wsl", "-e", "bash", "-lc", inner], {}, common.ROOT
        cache = common.cache_root()
        candidate = cache / "pyenv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        executable = str(candidate) if candidate.exists() else sys.executable
        environment = {
            "PYTHONPATH": str(common.ROOT / "services" / "intelligence"),
            **step.env,
        }
        return [executable] + list(step.args), environment, common.ROOT
    if step.kind == "php-docker":
        script = step.args[0]
        command = ["docker", "run", "--rm", "-v", f"{common.ROOT}:/src:ro",
                   PHP_IMAGE, "php", f"/src/{script}"]
        return command, {}, common.ROOT
    raise ValueError("unknown step kind: " + step.kind)


def sandbox_is_running(name, root=None):
    result = common.run_capture(
        dev_sandbox.compose_argv(name, ["ps", "--format", "json"], root=root), timeout=60,
    )
    if result["returncode"] != 0:
        return False
    services = {row["service"]: row for row in dev_sandbox.parse_ps(result["stdout"])}
    return all(
        services.get(service, {}).get("state") == "running"
        for service in ("wordpress", "db")
    )


def run_scenario(name, sandbox=None, root=None, fresh=False, slot_timeout=900,
                 keep_going=False, dry_run=False):
    started = time.perf_counter()
    stamp = time.strftime("%Y%m%dT%H%M%S")
    run_id = f"{sandbox or 'offline'}-{name}-{stamp}"
    steps = plan_scenario(name, sandbox, root)
    if dry_run:
        for index, step in enumerate(steps, 1):
            suffix = f" ({step.script})" if step.script else ""
            print(f"{index:>2}. [{step.kind:<14}] {step.name}{suffix}")
        return 0

    values = dev_sandbox.load(sandbox, root) if sandbox else {}
    font_state = {"status": "not-required"}
    if sandbox:
        if fresh:
            code = dev_sandbox.reset(sandbox, root=root, bootstrap_after=True)
            if code:
                print(f"sandbox reset failed with {code}", file=sys.stderr)
                return code
        elif not sandbox_is_running(sandbox, root):
            print(f"sandbox '{sandbox}' is not running; start it with "
                  f"python scripts/dev_sandbox.py up {sandbox} --mail", file=sys.stderr)
            return 1
        font_state = ensure_fonts()

    evidence_dir = (
        dev_sandbox.sandbox_dir(sandbox, root) / "e2e" / run_id
        if sandbox else common.evidence_root() / "e2e" / run_id
    )
    evidence_dir.mkdir(parents=True, exist_ok=True)
    context = {"run_id": run_id, "sandbox": sandbox}
    records = []
    manager = dev_slot.SlotManager(owner="e2e:" + (sandbox or "offline"))
    try:
        manager.acquire(timeout=slot_timeout, command=f"e2e {name}")
        for index, step in enumerate(steps, 1):
            command, environment, cwd = step_command(step, sandbox, values, context, root)
            step_started = time.perf_counter()
            result = common.run_capture(command, cwd=cwd, timeout=900, env=environment)
            seconds = round(time.perf_counter() - step_started, 2)
            safe_name = safe_step_name(step.name)
            log = evidence_dir / f"{index:02d}-{safe_name}.log"
            rendered = " ".join(command)
            secret = context.get("BAKATA_CI_ACCOUNT_PASSWORD")
            if secret:
                rendered = rendered.replace(secret, "***")
            log.write_text(
                "$ " + rendered + "\n\n" + result["stdout"]
                + ("\n[stderr]\n" + result["stderr"] if result["stderr"] else "") + "\n",
                encoding="utf-8",
            )
            if step.kind == "account-fixture" and result["returncode"] == 0:
                context.update(parse_account_output(result["stdout"]))
            records.append({
                "name": step.name, "kind": step.kind, "seconds": seconds,
                "returncode": result["returncode"], "log": str(log),
            })
            print(f"[{'ok' if result['returncode'] == 0 else 'FAIL':<4}] "
                  f"{seconds:>7.2f}s  {step.name}")
            if result["returncode"] != 0 and not keep_going:
                break
    finally:
        manager.release()
    failed = [record for record in records if record["returncode"] != 0]
    payload = {
        "schema": "bakata.dev.e2e.v1",
        "scenario": name,
        "sandbox": sandbox,
        "run_id": run_id,
        "project": values.get("COMPOSE_PROJECT_NAME") if values else None,
        "base_url": values.get("WP_URL") if values else None,
        "fonts": font_state,
        "started_at": common.utc_now(),
        "seconds": round(time.perf_counter() - started, 2),
        "status": "pass" if not failed and len(records) == len(steps) else "fail",
        "steps": records,
        "git_sha": common.run_capture(["git", "rev-parse", "HEAD"], timeout=30)["stdout"],
    }
    common.write_json(evidence_dir / "result.json", payload)
    print(f"\n{name}: {payload['status'].upper()} ({len(records)}/{len(steps)} steps, "
          f"{payload['seconds']}s)")
    print(f"evidence: {evidence_dir / 'result.json'}")
    return 0 if payload["status"] == "pass" else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="sandbox root (default: .sandbox)")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("list", help="list scenarios")
    plan_parser = subparsers.add_parser("plan", help="print scenario steps without running")
    plan_parser.add_argument("scenario", choices=SCENARIOS)
    plan_parser.add_argument("--sandbox", choices=sorted(dev_sandbox.ENVIRONMENTS))
    run_parser = subparsers.add_parser("run", help="run one scenario")
    run_parser.add_argument("scenario", choices=SCENARIOS)
    run_parser.add_argument("--sandbox", choices=sorted(dev_sandbox.ENVIRONMENTS))
    run_parser.add_argument("--fresh", action="store_true", help="recreate this sandbox first")
    run_parser.add_argument("--slot-timeout", type=float, default=900)
    run_parser.add_argument("--keep-going", action="store_true")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        if args.command == "list":
            for name in SCENARIOS:
                scope = "sandbox" if name in SANDBOX_SCENARIOS else "offline"
                print(f"{name:<18} {scope}")
            return 0
        if args.command == "plan":
            return run_scenario(args.scenario, args.sandbox, args.root, dry_run=True)
        return run_scenario(args.scenario, args.sandbox, args.root, args.fresh,
                            args.slot_timeout, args.keep_going)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"E2E failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

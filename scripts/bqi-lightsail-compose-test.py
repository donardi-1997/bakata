#!/usr/bin/env python3
"""Static safety contracts for the single QA Compose lifecycle entry point."""

import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/bqi-lightsail-compose.sh"
MANIFEST = ROOT / "infra/bqi-lightsail/runtime-manifest.json"
VALIDATOR = ROOT / "scripts/bqi-lightsail-validate.py"


def sha256_lf(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)


manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
script = SCRIPT.read_text(encoding="utf-8")

check(manifest.get("schema") == 1, "unsupported lifecycle manifest schema")
for name, path in {
    "compose": ROOT / "infra/bqi-lightsail/compose.yaml",
    "qa_guard": ROOT / "infra/bqi-lightsail/mu-plugins/qa-guard.php",
    "cart_batch_helper": ROOT / "infra/bqi-lightsail/mu-plugins/00-qa-cart-remove-batch.php",
    "compose_wrapper": SCRIPT,
    "validator": VALIDATOR,
}.items():
    check(
        manifest["source_sha256"].get(name) == sha256_lf(path),
        f"manifest source hash mismatch: {name}",
    )
for name in ("compose", "qa_guard", "cart_batch_helper"):
    check(
        re.fullmatch(r"[0-9a-f]{64}", manifest["rollback_sha256"].get(name, "")) is not None,
        f"rollback hash is invalid: {name}",
    )
    if name != "compose":
        check(
            manifest["rollback_sha256"][name] == manifest["source_sha256"][name],
            f"rollback must preserve the candidate's same-source contract: {name}",
        )
check(
    manifest["rollback_sha256"]["compose"] != manifest["source_sha256"]["compose"],
    "the previous Compose digest must remain accepted for rollback",
)
check(
    manifest["rollback_sha256"]["compose"]
    == "0abaa4e2ace6b6316ed4a8633a37bfb496e87730bec77b89b664e42d27202476",
    "the prior active Compose digest changed unexpectedly",
)

check("env -i" in script, "Compose must run in an isolated environment")
check('QA_FIXTURES_DIR="$FIXTURES"' in script, "fixture path is not set per Compose call")
check('"$APPROVAL_FLAG=$approval"' in script, "approval flag is not explicit per Compose call")
check(
    re.search(r"(?m)^\s*(?:source|\.)\s", script) is None
    and re.search(r"(?m)^\s*set\s+-a\b", script) is None,
    "Compose env must not be sourced/exported",
)
check('compose "$approval" "$webhook_approval" --profile bootstrap config --quiet' in script, "bootstrap profile is not preflighted")
check('python3 "$VALIDATOR"' in script, "resolved Compose validation is missing")
check("validate_env_and_paths" in script and "validate_host_routes_and_networks" in script, "path/network preflight is incomplete")
check("load_manifest" in script and "validate_backup" in script, "source/rollback hash preflight is incomplete")
check("rollback_from_backup" in script and "prepare_compose 0" in script, "rollback does not reuse Compose preflight")
check('ACTION == preflight || $ACTION == deploy' in script, "preflight/deploy actions are missing")
check("validate_backup \"$directory\"" in script and "prepare_compose 0 \"$directory/compose.yaml\"" in script, "deploy/rollback backup preflight is missing")
check("backup=$(create_backup \"$before\")" in script, "deploy must create its own fresh rollback snapshot")
check("readonly WEBHOOK_APPROVAL_FLAG=BQI_QA_MP_WEBHOOK_APPROVED" in script, "webhook approval variable is not pinned")
check("readonly WEBHOOK_SECRET_FLAG=BQI_QA_MP_WEBHOOK_SECRET" in script, "webhook secret variable is not pinned")
check("WEBHOOK_APPROVAL=0" in script, "webhook approval is not default-off")
check('if [[ ${2:-} == --enable-webhook ]]' in script, "webhook approval is not an explicit deploy-only option")
check('"$WEBHOOK_APPROVAL_FLAG=$webhook_approval"' in script, "Compose does not receive the explicit webhook approval")
check('webhook_secret_override+=("$WEBHOOK_SECRET_FLAG=")' in script, "disabled webhook secret is not withheld from WordPress")
check('"$WEBHOOK_APPROVAL_FLAG=0"' in script, "rollback does not force webhook approval off")
check("WEBHOOK_APPROVAL_FLAG" in script[script.index("validate_env_and_paths()"):script.index("validate_host_routes_and_networks()")], "store.env can persist webhook approval")
check('--lifecycle --webhook-approval "$webhook_approval" >/dev/null' in script, "lifecycle config does not bind the validator to the explicit webhook request")
check('fields[0] == "default"' in script, "host-route preflight must handle the default route")
check("rollback_baseline" in script and "validate_runtime_safety" in script, "rollback must recover a failed WordPress before live probes")
check("external: true" not in script, "network topology belongs in versioned Compose, not an imperative side effect")
check("up -d --no-deps --force-recreate --wait --wait-timeout 120 wordpress" in script, "lifecycle action may recreate non-WP services")

print("BQI Compose lifecycle contracts: PASS")

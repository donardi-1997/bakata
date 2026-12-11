#!/usr/bin/env python3
"""Validate the required parallel CI layout and preserve the legacy test inventory."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

from security_gate import EXPECTED_SECURITY_JOBS

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / ".github/workflows/ci.yml"
NIGHTLY = ROOT / ".github/workflows/bci-nightly.yml"
MANIFEST = ROOT / "docs/ci/required-step-manifest.json"
VALIDATION_JOBS = frozenset({
    "offline_contracts", "backup_restore", "intelligence_runtime", "store_runtime",
    "browser_admin", "browser_catalog", "browser_commerce", "browser_product_account",
})
SERIAL_JOBS = {
    "serial_offline_contracts": "offline_contracts",
    "serial_backup_restore": "backup_restore",
    "serial_intelligence_runtime": "intelligence_runtime",
    "serial_store_runtime": "store_runtime",
    "serial_browser_admin": "browser_admin",
    "serial_browser_catalog": "browser_catalog",
    "serial_browser_commerce": "browser_commerce",
    "serial_browser_product_account": "browser_product_account",
}
SERIAL_ARTIFACTS = {
    "serial_offline_contracts": ("bba-offline-evidence",),
    "serial_store_runtime": ("store-runtime-evidence",),
    "serial_intelligence_runtime": ("intelligence-runtime-evidence",),
    "serial_browser_admin": ("browser-admin-qa",),
    "serial_browser_catalog": ("browser-catalog-qa",),
    "serial_browser_commerce": ("browser-commerce-qa",),
    "serial_browser_product_account": ("browser-product-account-qa",),
}
SERIAL_IF = (
    "${{ github.event_name == 'workflow_dispatch' "
    "&& startsWith(inputs.bci_request_id, 'serial-control-') }}"
)
SERIAL_GATE_IF = (
    "${{ always() && github.event_name == 'workflow_dispatch' "
    "&& startsWith(inputs.bci_request_id, 'serial-control-') }}"
)
CONSUMER_FIXTURE_STEPS = {
    "intelligence_runtime": {
        "Intelligence jobs — persistent offline scheduler smoke": "scheduler result ci-fixture > /tmp/bakata-job-result.json",
    },
    "store_runtime": {
        "Intelligence jobs — persistent offline scheduler smoke": "scheduler result ci-fixture > /tmp/bakata-job-result.json",
        "Intelligence approved draft — ledger to inert WooCommerce fixture": (
            "scripts/fixture-bif-experiment.py --review-roundtrip"
        ),
    },
    "browser_catalog": {
        "Capture empty-catalog homepage baseline": "http://localhost:8080/ -o /tmp/bakata-home.html",
    },
    "browser_commerce": {
        "Prepare public storefront configuration": "woocommerce_coming_soon no",
        "Prepare published shipping-policy fixture": "scripts/footer-fixtures-ci.php",
        "Browser QA — cart quantities, coupon and removal": "scripts/cart-fixtures-ci.php",
        "Browser QA — full funnel sale with simulated payment": "scripts/funnel-order-verify.php",
    },
    "browser_product_account": {
        "Prepare public storefront configuration": "woocommerce_coming_soon no",
        "Prepare published shipping-policy fixture": "scripts/footer-fixtures-ci.php",
        "Browser QA — shop filters and pagination": "scripts/shop-fixtures-ci.php",
        "Browser QA — product detail and variants": "scripts/product-fixtures-ci.php",
        "Browser QA — customer account and order isolation": "scripts/account-fixtures-ci.php",
    },
}
PR_GROUP = "${{ github.event_name == 'pull_request' && github.ref || github.run_id }}"
PR_CANCEL = "cancel-in-progress: ${{ github.event_name == 'pull_request' }}"


def validate_pr_cancellation(workflows):
    """Require stale-PR cancellation on validation workflows, never unconditional cancel."""
    if not isinstance(workflows, dict) or not workflows:
        raise ValueError("workflow inventory missing")
    count = 0
    for name, text in workflows.items():
        if not isinstance(name, str) or not isinstance(text, str):
            raise ValueError("invalid workflow inventory")
        header = text.split("jobs:\n", 1)[0]
        has_pr = re.search(r"^  pull_request:\s*$", header, re.M) is not None
        if has_pr:
            count += 1
            if PR_GROUP not in header or PR_CANCEL not in header:
                raise ValueError(f"{name} must cancel only superseded pull_request runs")
        elif re.search(r"^  cancel-in-progress:\s*(?:true|\$\{\{[^}]*\}\})", header, re.M):
            if not re.search(r"^  cancel-in-progress:\s*false\s*$", header, re.M):
                raise ValueError(f"{name} must not cancel non-PR validations or deployments")
    return count


def validate_required_check_uniqueness(workflows):
    """Ensure no other Actions job can publish the protected `checks` context."""
    matches = []
    for workflow_name, text in workflows.items():
        if "jobs:\n" not in text:
            continue
        for job_id, block in job_blocks(text).items():
            context = _job_setting(block, "name") or job_id
            if context == "checks":
                matches.append((workflow_name, job_id))
    if matches != [("ci.yml", "checks")]:
        raise ValueError(
            "protected status context 'checks' must be unique to ci.yml job checks"
        )


def job_blocks(text):
    start = text.find("jobs:\n")
    if start < 0:
        raise ValueError("missing jobs section")
    body = text[start + len("jobs:\n"):]
    matches = list(re.finditer(r"^  ([A-Za-z0-9_-]+):[ \t]*$", body, re.M))
    if not matches:
        raise ValueError("no workflow jobs")
    return {
        match.group(1): body[match.end():matches[i + 1].start() if i + 1 < len(matches) else len(body)]
        for i, match in enumerate(matches)
    }


def step_names(job):
    start = re.search(r"^    steps:\n", job, re.M)
    if not start:
        return []
    body = job[start.end():]
    steps = re.split(r"(?=^      - )", body, flags=re.M)
    names = []
    for step in steps:
        first = step.splitlines()[0] if step.splitlines() else ""
        named = re.match(r"^      - name: (.+)$", first)
        uses = re.match(r"^      - uses: (.+)$", first)
        if named:
            names.append(named.group(1))
        elif uses:
            names.append(uses.group(1))
        elif first.startswith("      - "):
            names.append(first.removeprefix("      - "))
    return names


def _needs(job):
    match = re.search(r"^    needs: \[([^\]]*)\]\s*$", job, re.M)
    if not match:
        raise ValueError("gate needs must be a literal job list")
    return {item.strip() for item in match.group(1).split(",") if item.strip()}


def _step_section(job):
    match = re.search(r"^    steps:\n", job, re.M)
    if not match:
        raise ValueError("validation job is missing its steps")
    return job[match.start():]


def _job_prefix(job):
    match = re.search(r"^    steps:\n", job, re.M)
    if not match:
        raise ValueError("validation job is missing its steps")
    return job[:match.start()]


def _job_setting(job, name):
    match = re.search(rf"^    {re.escape(name)}: ([^\n]+)$", job, re.M)
    return match.group(1).strip() if match else None


def _without_needs(prefix):
    return re.sub(r"(?m)^    needs: \[[^\]]*\]\n", "", prefix)


def _without_if(prefix):
    return re.sub(r"(?m)^    if: .*\n", "", prefix)


def _normalize_serial_artifacts(serial_name, serial_steps, parallel_steps):
    for artifact in SERIAL_ARTIFACTS.get(serial_name, ()):
        parallel_marker = f"name: {artifact}-"
        serial_marker = f"name: serial-{artifact}-"
        expected_count = parallel_steps.count(parallel_marker)
        if (
            expected_count == 0
            or serial_steps.count(serial_marker) != expected_count
            or serial_steps.count(parallel_marker) != 0
        ):
            raise ValueError(
                f"serial control artifacts must have unique names for lane {serial_name}"
            )
        serial_steps = serial_steps.replace(serial_marker, parallel_marker)
    return serial_steps


def validate_serial_control(ci_text):
    """Keep the opt-in serial control identical to parallel Full CI and non-bypassable."""
    jobs = job_blocks(ci_text)
    if set(SERIAL_JOBS) - set(jobs) or "serial_control_gate" not in jobs:
        raise ValueError("serial control must contain all eight lanes and its separate gate")

    order = list(SERIAL_JOBS)
    for index, (serial_name, parallel_name) in enumerate(SERIAL_JOBS.items()):
        serial_job = jobs[serial_name]
        source_job = jobs[parallel_name]
        serial_steps = _step_section(serial_job)
        source_steps = _step_section(source_job)
        if _normalize_serial_artifacts(serial_name, serial_steps, source_steps) != source_steps:
            raise ValueError(f"serial control steps drifted from parallel Full CI lane {parallel_name}")
        serial_prefix = _job_prefix(serial_job)
        source_prefix = _job_prefix(source_job)
        condition = _job_setting(serial_prefix, "if")
        if condition != SERIAL_IF:
            raise ValueError(f"serial control lane {serial_name} must be opt-in to the manual serial request")
        if _without_if(_without_needs(serial_prefix)) != source_prefix:
            raise ValueError(f"serial control job configuration differs from parallel Full CI lane {parallel_name}")
        expected_needs = {"checks"} if index == 0 else {order[index - 1]}
        if _needs(serial_job) != expected_needs:
            raise ValueError(f"serial control lanes must execute after checks and in order; invalid dependency for {serial_name}")

    gate = jobs["serial_control_gate"]
    gate_prefix = _job_prefix(gate)
    if _job_setting(gate_prefix, "if") != SERIAL_GATE_IF:
        raise ValueError("serial control gate must always evaluate only for the manual serial request")
    if _needs(gate) != set(SERIAL_JOBS):
        raise ValueError("serial control gate must evaluate all eight serial lane results")
    if (
        _job_setting(gate_prefix, "runs-on") != "ubuntu-24.04"
        or _job_setting(gate_prefix, "timeout-minutes") != "2"
        or "BCI_NEEDS_JSON: ${{ toJSON(needs) }}" not in gate
        or "python3 scripts/bci_gate.py --serial-control" not in gate
    ):
        raise ValueError("serial control gate must use the exact-result fail-closed serial gate")
    return {
        "serial_lanes": list(SERIAL_JOBS.values()),
        "serial_gate": "serial_control_gate (manual measurement only; checks remains the required PR gate)",
    }


def validate_workflow_digest(ci_text, manifest):
    if not isinstance(manifest, dict):
        raise ValueError("invalid required-step manifest")
    expected = manifest.get("ci_workflow_sha256")
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("required CI workflow digest is missing or invalid")
    observed = hashlib.sha256(ci_text.encode("utf-8")).hexdigest()
    if observed != expected:
        raise ValueError(
            "CI workflow content changed without an explicit required-step manifest review"
        )


def validate(ci_text, nightly_text, manifest, workflow_sources=None):
    if not isinstance(manifest, dict) or manifest.get("version") != 1:
        raise ValueError("unsupported required-step manifest")
    if manifest.get("ci_topology") != "foundation-eight-security-candidate-v1":
        raise ValueError("unsupported candidate CI topology")
    jobs = job_blocks(ci_text)
    expected_names = manifest.get("required_steps")
    if not isinstance(expected_names, list) or not expected_names or any(
        not isinstance(name, str) or not name for name in expected_names
    ):
        raise ValueError("invalid required-step inventory")

    if "deploy_dev" in jobs:
        raise ValueError("legacy Dev CD must remain retired")
    runnable = {
        name for name, block in jobs.items()
        if re.search(r"^    runs-on:", block, re.M)
    }
    expected_runnable = VALIDATION_JOBS | set(SERIAL_JOBS) | {"checks", "serial_control_gate"}
    if set(jobs) != expected_runnable | {"security_validation"} or runnable != expected_runnable:
        raise ValueError("workflow jobs differ from the explicit Full CI and serial-control inventory")
    all_steps = [step for name, block in jobs.items() if name in VALIDATION_JOBS for step in step_names(block)]
    missing = sorted(set(expected_names) - set(all_steps))
    if missing:
        raise ValueError("required validation step missing: " + ", ".join(missing))
    if len(set(expected_names)) != len(expected_names):
        raise ValueError("duplicate required step in manifest")
    for job_name, expected in CONSUMER_FIXTURE_STEPS.items():
        names = set(step_names(jobs[job_name]))
        missing_names = sorted(set(expected) - names)
        if missing_names:
            raise ValueError(
                f"consumer fixtures must be regenerated in {job_name}: "
                + ", ".join(missing_names)
            )
        for step_name, command in expected.items():
            if command not in jobs[job_name]:
                raise ValueError(f"consumer fixture command missing in {job_name}: {step_name}")

    security_job = jobs.get("security_validation")
    if (
        security_job is None
        or _job_setting(security_job, "uses")
        != "./.github/workflows/security-supply-chain.yml"
        or security_job.strip() != (
            "name: Security supply-chain validations\n"
            "    uses: ./.github/workflows/security-supply-chain.yml\n"
            "    permissions:\n      contents: read"
        )
    ):
        raise ValueError("required security workflow must be called unconditionally")

    if workflow_sources is None:
        try:
            workflow_sources = {
                path.name: path.read_text(encoding="utf-8")
                for path in sorted((ROOT / ".github/workflows").glob("*.y*ml"))
            }
        except OSError as exc:
            raise ValueError("required workflow source is missing") from exc
    validate_required_check_uniqueness(workflow_sources)
    security_text = workflow_sources.get("security-supply-chain.yml")
    if not isinstance(security_text, str):
        raise ValueError("required security workflow is missing")
    security_header = security_text.split("jobs:\n", 1)[0]
    if (
        re.search(r"^  workflow_call:\s*$", security_header, re.M) is None
        or re.search(r"^  pull_request:\s*$", security_header, re.M) is not None
        or re.search(r"^  push:\s*$", security_header, re.M) is not None
        or re.search(r"^    paths:\s*$", security_header, re.M) is not None
    ):
        raise ValueError("security workflow must be reusable and cannot be path-filtered")
    security_jobs = job_blocks(security_text)
    if set(security_jobs) != EXPECTED_SECURITY_JOBS | {"security-gate"}:
        raise ValueError("security workflow job inventory differs from the complete evidence contract")
    security_gate = security_jobs.get("security-gate")
    security_gate_if = (
        _job_setting(_job_prefix(security_gate), "if")
        if security_gate is not None else None
    )
    expected_security_gate_if = "${{ always() && github.event_name != 'schedule' }}"
    if (
        security_gate is None
        or security_gate_if != expected_security_gate_if
        or _needs(security_gate) != EXPECTED_SECURITY_JOBS
        or "SECURITY_NEEDS_JSON: ${{ toJSON(needs) }}" not in security_gate
        or "SECURITY_INVENTORY_JSON: ${{ needs.inventory.outputs.matrix }}" not in security_gate
        or "python3 scripts/security_gate.py" not in security_gate
        or "pattern: supply-*-${{ github.run_id }}-${{ github.run_attempt }}" not in security_gate
        or "pattern: consolidated-*-${{ github.run_id }}-${{ github.run_attempt }}" not in security_gate
    ):
        raise ValueError("security workflow must run the complete fail-closed evidence gate")
    expected_security_job_if = "github.event_name != 'schedule'"
    for name in (
        "mariadb-gosu-pilot",
        "python-alpine-compatibility",
        "mariadb-qa-official-alternative",
        "wordpress-fpm-alpine-alternative",
    ):
        if _job_setting(security_jobs[name], "if") != expected_security_job_if:
            raise ValueError(f"security candidate job may be skipped for a required event: {name}")

    security_digest = manifest.get("security_workflow_sha256")
    if (not isinstance(security_digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", security_digest)
            or hashlib.sha256(security_text.encode("utf-8")).hexdigest() != security_digest):
        raise ValueError("security workflow content changed without explicit digest review")

    gate = jobs.get("checks")
    if gate is None or "${{ always() }}" not in gate:
        raise ValueError("required checks aggregate must always evaluate")
    if _needs(gate) != VALIDATION_JOBS | {"security_validation"}:
        raise ValueError("required checks aggregate must depend on every validation and security job and no others")
    if "BCI_NEEDS_JSON: ${{ toJSON(needs) }}" not in gate or "python3 scripts/bci_gate.py" not in gate:
        raise ValueError("required checks aggregate must call the exact-result fail-closed gate")
    for name in VALIDATION_JOBS:
        block = jobs[name]
        pre_steps = block.split("    steps:\n", 1)[0]
        if re.search(r"^    if:", pre_steps, re.M):
            raise ValueError(f"validation job {name} must not be conditionally skipped")
    validate_serial_control(ci_text)

    concurrency = ci_text.split("jobs:\n", 1)[0]
    if PR_CANCEL not in concurrency or PR_GROUP not in concurrency:
        raise ValueError("only obsolete pull_request validations may be cancelled")
    nightly_names = manifest.get("nightly_steps")
    if not isinstance(nightly_names, list) or not nightly_names:
        raise ValueError("invalid nightly diagnostics inventory")
    ci_names = set(step for block in jobs.values() for step in step_names(block))
    for name in nightly_names:
        if name in ci_names or name not in step_names("\n" + nightly_text):
            raise ValueError(f"nightly diagnostic must be outside required CI and present in nightly: {name}")
    if "continue-on-error: true" not in nightly_text:
        raise ValueError("Lighthouse must remain diagnostic and non-blocking")
    return {
        "validation_jobs": sorted(VALIDATION_JOBS),
        "serial_control_jobs": list(SERIAL_JOBS),
        "required_steps": len(expected_names),
        "nightly_diagnostics": nightly_names,
        "gate": "checks (always; eight validation lanes plus fail-closed security workflow)",
        "deployment": "legacy Dev CD retired",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", required=True)
    args = parser.parse_args()
    del args
    try:
        workflow_sources = {
            path.name: path.read_text(encoding="utf-8")
            for path in sorted((ROOT / ".github/workflows").glob("*.y*ml"))
        }
        cancellation_count = validate_pr_cancellation(workflow_sources)
        ci_text = SOURCE.read_text(encoding="utf-8")
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        report = validate(ci_text, NIGHTLY.read_text(encoding="utf-8"), manifest)
        validate_workflow_digest(ci_text, manifest)
        report["pull_request_workflows_with_safe_cancellation"] = cancellation_count
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"BCI CI contract rejected: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

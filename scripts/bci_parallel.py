#!/usr/bin/env python3
"""Validate the required parallel CI layout and preserve the legacy test inventory."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / ".github/workflows/ci.yml"
SERIAL_CONTROL = ROOT / ".github/workflows/ci-serial-control.yml"
NIGHTLY = ROOT / ".github/workflows/bci-nightly.yml"
MANIFEST = ROOT / "docs/ci/required-step-manifest.json"
VALIDATION_JOBS = frozenset({
    "offline_contracts", "backup_restore", "store_runtime",
    "browser_admin", "browser_catalog", "browser_commerce",
})
CONSUMER_FIXTURE_STEPS = {
    "store_runtime": {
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


def _without_needs(prefix):
    return re.sub(r"(?m)^    needs: \[[^\]]*\]\n", "", prefix)


def validate_serial_control(serial_text, ci_text):
    """Keep manual serial measurements on the exact parallel lane steps and gate."""
    header = serial_text.split("jobs:\n", 1)[0]
    if not re.search(r"^  workflow_dispatch:\s*$", header, re.M):
        raise ValueError("serial control must be manually dispatched only")
    if re.search(r"^  (?:push|pull_request|schedule):", header, re.M):
        raise ValueError("serial control must not run on pushes, PRs or schedules")
    if "permissions:\n  contents: read\n" not in header:
        raise ValueError("serial control must use read-only repository permissions")
    if "cancel-in-progress: false" not in header:
        raise ValueError("serial control must never cancel an active measurement")
    if "${{ inputs.bci_control_id }}" not in header:
        raise ValueError("serial control must label its manually dispatched measurement")

    serial_jobs = job_blocks(serial_text)
    source_jobs = job_blocks(ci_text)
    expected_jobs = VALIDATION_JOBS | {"serial_control_gate"}
    if set(serial_jobs) != expected_jobs:
        raise ValueError("serial control must contain exactly the six Full CI lanes and its separate gate")

    order = [
        "offline_contracts", "backup_restore", "store_runtime",
        "browser_admin", "browser_catalog", "browser_commerce",
    ]
    for index, name in enumerate(order):
        serial_job = serial_jobs[name]
        source_job = source_jobs[name]
        if _step_section(serial_job) != _step_section(source_job):
            raise ValueError(f"serial control steps drifted from parallel Full CI lane {name}")
        serial_prefix = _job_prefix(serial_job)
        source_prefix = _job_prefix(source_job)
        pre_steps = serial_prefix
        if re.search(r"^    if:", pre_steps, re.M):
            raise ValueError(f"serial control lane {name} must not be conditionally skipped")
        if _without_needs(serial_prefix) != source_prefix:
            raise ValueError(f"serial control job configuration differs from parallel Full CI lane {name}")
        if index == 0:
            if re.search(r"^    needs:", pre_steps, re.M):
                raise ValueError("first serial control lane must not depend on another job")
        elif _needs(serial_job) != {order[index - 1]}:
            raise ValueError(f"serial control lanes must execute in order; invalid dependency for {name}")

    gate = serial_jobs["serial_control_gate"]
    if "${{ always() }}" not in gate or _needs(gate) != VALIDATION_JOBS:
        raise ValueError("serial control gate must always evaluate all six lane results")
    gate_prefix = _job_prefix(gate).replace(
        "    # Measurement-only gate; the required PR check remains checks.",
        "    # Stable required-check name; fail closed on failed, skipped or cancelled jobs.",
        1,
    )
    if gate_prefix != _job_prefix(source_jobs["checks"]):
        raise ValueError("serial control aggregate configuration differs from the fail-closed Full CI gate")
    if (
        "BCI_NEEDS_JSON: ${{ toJSON(needs) }}" not in gate
        or "python3 scripts/bci_gate.py" not in gate
    ):
        raise ValueError("serial control gate must use the exact-result fail-closed gate")
    return {
        "serial_lanes": order,
        "serial_gate": "serial_control_gate (measurement only; not a required PR check)",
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


def validate(ci_text, nightly_text, manifest):
    if not isinstance(manifest, dict) or manifest.get("version") != 1:
        raise ValueError("unsupported required-step manifest")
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
        if re.search(r"^    runs-on:", block, re.M) and name != "checks"
    }
    if runnable != VALIDATION_JOBS:
        raise ValueError("validation jobs differ from the explicit fail-closed gate inventory")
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

    gate = jobs.get("checks")
    if gate is None or "${{ always() }}" not in gate:
        raise ValueError("required checks aggregate must always evaluate")
    if _needs(gate) != VALIDATION_JOBS:
        raise ValueError("required checks aggregate must depend on every validation job and no others")
    if "BCI_NEEDS_JSON: ${{ toJSON(needs) }}" not in gate or "python3 scripts/bci_gate.py" not in gate:
        raise ValueError("required checks aggregate must call the exact-result fail-closed gate")
    for name in VALIDATION_JOBS:
        block = jobs[name]
        pre_steps = block.split("    steps:\n", 1)[0]
        if re.search(r"^    if:", pre_steps, re.M):
            raise ValueError(f"validation job {name} must not be conditionally skipped")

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
        "validation_jobs": sorted(runnable),
        "required_steps": len(expected_names),
        "nightly_diagnostics": nightly_names,
        "gate": "checks (always; exact successful needs set)",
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
        serial_text = SERIAL_CONTROL.read_text(encoding="utf-8")
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        report = validate(ci_text, NIGHTLY.read_text(encoding="utf-8"), manifest)
        report.update(validate_serial_control(serial_text, ci_text))
        validate_workflow_digest(ci_text, manifest)
        report["pull_request_workflows_with_safe_cancellation"] = cancellation_count
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"BCI CI contract rejected: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

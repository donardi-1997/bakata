#!/usr/bin/env python3
"""Render a shadow CI from the legacy checks steps; fail on unsupported layout."""
import argparse
from pathlib import Path
import re
import sys

HEADER = "# Generated from ci.yml by scripts/bci_parallel.py; do not hand edit.\nname: BCI parallel foundation shadow\non:\n  pull_request:\n    branches: [main]\n    paths:\n      - '.github/workflows/ci.yml'\n      - '.github/workflows/bci-*.yml'\n      - '.github/actions/bci-*/**'\n      - 'scripts/bci_*.py'\n      - 'scripts/test_bci_*.py'\n      - 'docs/ci/**'\n  workflow_dispatch:\npermissions:\n  contents: read\nconcurrency:\n  group: bci-parallel-${{ github.event_name == 'pull_request' && github.ref || github.run_id }}\n  cancel-in-progress: ${{ github.event_name == 'pull_request' }}\njobs:\n  parity:\n    runs-on: ubuntu-24.04\n    timeout-minutes: 5\n    steps:\n      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n        with:\n          persist-credentials: false\n      - name: Verify generated workflow and strict gate tests\n        run: |\n          set -euo pipefail\n          python3 scripts/bci_parallel.py --check\n          python3 -m unittest discover -s scripts -p 'test_bci_*.py' -v\n"
TAIL = "  aggregate:\n    name: bci-foundation-shadow-gate\n    needs: [parity, offline-contracts, store-runtime, backup-restore]\n    if: ${{ always() }}\n    runs-on: ubuntu-24.04\n    timeout-minutes: 5\n    steps:\n      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n        with:\n          persist-credentials: false\n      - name: Require all expected jobs to succeed\n        env:\n          BCI_NEEDS_JSON: ${{ toJSON(needs) }}\n        run: python3 scripts/bci_gate.py\n"

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / ".github/workflows/ci.yml"
TARGET = ROOT / ".github/workflows/bci-parallel-foundation.yml"
PREP = "Validate theme JSON and shell"
BOOTSTRAP = "Bootstrap local store"
BACKUP = "Backup consistency and isolated restore drill"
BCC = "Conversational commerce (BCC) — offline unit and contract tests"


def name(block):
    return re.sub(r"^      - (name|uses): ", "", block.splitlines()[0])


def source_blocks(text):
    start = text.index("    steps:\n", text.index("  checks:\n")) + len("    steps:\n")
    end = text.index("  deploy_dev:\n", start)
    body = text[start:end].rstrip()
    if not body.startswith("      - "):
        raise ValueError("unsupported checks layout")
    blocks = [part.rstrip() + "\n" for part in re.split(r"(?=^      - )", body, flags=re.M) if part]
    if len(blocks) < 3 or not name(blocks[0]).startswith("actions/checkout@") or not name(blocks[1]).startswith("actions/setup-node@"):
        raise ValueError("unsupported setup")
    if len({name(b) for b in blocks}) != len(blocks):
        raise ValueError("duplicate step name")
    return blocks


def partition(blocks):
    setup, tests = blocks[:2], blocks[2:]
    names = [name(b) for b in tests]
    lookup = dict(zip(names, tests))
    def section(first, last):
        lo, hi = names.index(first), names.index(last)
        if lo >= hi:
            raise ValueError("invalid section ordering")
        return tests[lo:hi]
    offline = (section("Validate PHP syntax", BOOTSTRAP) + [lookup[BCC]]
               + section("Dropify offline tools — syntax and quarantine callbacks",
                         "Dropify reservation — concurrent isolated MariaDB claimants"))
    removed = {name(b) for b in offline if name(b) != PREP} | {BACKUP}
    runtime = [b for b in tests if name(b) not in removed]
    # Different artifact name prevents collision with original CI in the same PR.
    runtime = [b.replace("name: homepage-qa-", "name: bci-shadow-homepage-qa-")
               if name(b) == "Upload browser QA evidence" else b for b in runtime]
    if not any(name(b) == "Upload browser QA evidence" and "name: bci-shadow-homepage-qa-" in b for b in runtime):
        raise ValueError("unsupported artifact naming")
    backup = [lookup[n] for n in (PREP, BOOTSTRAP, BACKUP, "Diagnostic logs", "Clean up")]
    return {"offline-contracts": setup + offline, "store-runtime": setup + runtime,
            "backup-restore": setup + backup}


def render(text):
    lanes = partition(source_blocks(text))
    return HEADER + "".join(
        f"  {lane}:\n    runs-on: ubuntu-24.04\n    timeout-minutes: 20\n    steps:\n" + "".join(steps)
        for lane, steps in lanes.items()
    ) + TAIL


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    args = parser.parse_args()
    try:
        expected = render(SOURCE.read_text(encoding="utf-8"))
        if args.write:
            TARGET.write_text(expected, encoding="utf-8")
        elif TARGET.read_text(encoding="utf-8") != expected:
            raise ValueError("shadow differs from source: review dependencies and regenerate")
    except (OSError, ValueError, KeyError) as exc:
        print(f"BCI parity rejected: {exc}", file=sys.stderr)
        return 1
    print("BCI shadow parity OK (step bodies and lane structure; not runtime equivalence)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

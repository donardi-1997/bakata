#!/usr/bin/env python3
"""Run BCI Python tests on the local OS without hiding real failures.

On Windows some upstream contracts exercise POSIX-only primitives (fcntl,
O_NOFOLLOW, symlink privileges). Those modules are reported as SKIP with the
exact reason; any other non-zero result stays a FAIL and fails the command.
On POSIX every failure is a failure.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

ENVIRONMENT_SKIPS = (
    ("no module named 'fcntl'", "fcntl is POSIX-only"),
    ("has no attribute 'o_nofollow'", "O_NOFOLLOW is POSIX-only"),
    ("winerror 1314", "symlink privilege is not enabled"),
    ("a required privilege is not held", "symlink privilege is not enabled"),
    ("requiere el privilegio", "symlink privilege is not enabled"),
)


def classify(platform_name, returncode, output):
    """Return (status, reason): pass, skip only for known OS limits, or fail."""
    if returncode == 0:
        return "pass", ""
    if platform_name.startswith("win"):
        lowered = (output or "").lower()
        for marker, reason in ENVIRONMENT_SKIPS:
            if marker in lowered:
                return "skip", reason
    for line in reversed((output or "").splitlines()):
        if line.startswith(("FAILED", "ERROR:", "FAIL:")):
            return "fail", line.strip()[:200]
    return "fail", f"exit code {returncode}"


def discover(pattern):
    return sorted(path.stem for path in SCRIPTS.glob(pattern) if path.suffix == ".py")


def run_module(module, timeout=300):
    started = time.perf_counter()
    try:
        result = subprocess.run(
            [sys.executable, "-m", module, "-v"], cwd=SCRIPTS,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        returncode, output = result.returncode, result.stdout
    except subprocess.TimeoutExpired:
        returncode, output = 124, f"timeout after {timeout}s"
    status, reason = classify(sys.platform, returncode, output)
    return {"module": module, "status": status, "reason": reason,
            "seconds": round(time.perf_counter() - started, 3)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pattern", default="test_bci_*.py")
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    modules = discover(args.pattern)
    if not modules:
        print(f"no tests matched {args.pattern}", file=sys.stderr)
        return 1
    results = [run_module(module, args.timeout) for module in modules]
    if args.json:
        print(json.dumps({"pattern": args.pattern, "platform": sys.platform,
                          "results": results}, indent=2, sort_keys=True))
    else:
        for row in results:
            suffix = f" ({row['reason']})" if row["reason"] else ""
            print(f"{row['status'].upper():<5} {row['module']}{suffix}")
        counts = {status: sum(1 for row in results if row["status"] == status)
                  for status in ("pass", "skip", "fail")}
        total = sum(row["seconds"] for row in results)
        print(f"\nSummary: {counts['pass']} pass, {counts['skip']} skip, "
              f"{counts['fail']} fail in {total:.2f}s")
    return 0 if all(row["status"] != "fail" for row in results) else 1


if __name__ == "__main__":
    sys.exit(main())

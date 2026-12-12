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
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
FAILURE = re.compile(r"^(?:FAIL|ERROR): (\S+) \(([^)]+)\)", re.M)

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
    row = {"module": module, "status": status, "reason": reason,
           "seconds": round(time.perf_counter() - started, 3)}
    if status == "fail":
        row["output"] = output or ""
    return row


def failing_modules(output):
    """Module names implicated by unittest FAIL/ERROR lines."""
    modules = set()
    for name, location in FAILURE.findall(output or ""):
        modules.add(name if location.startswith("unittest.loader") else location.split(".")[0])
    return sorted(modules)


def run_batch(modules, timeout=300):
    """Run every module in one process; isolate only the failing modules.

    Returns (records, batch_seconds) or (None, batch_seconds) when the batch
    failed for an unattributable reason and the caller must fall back.
    """
    started = time.perf_counter()
    try:
        result = subprocess.run(
            [sys.executable, "-m", "unittest", *modules, "-v"], cwd=SCRIPTS,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        returncode, output = result.returncode, result.stdout
    except subprocess.TimeoutExpired:
        returncode, output = 124, f"timeout after {timeout}s"
    batch_seconds = round(time.perf_counter() - started, 3)
    if returncode == 0:
        return [
            {"module": module, "status": "pass", "reason": "", "seconds": None}
            for module in modules
        ], batch_seconds
    failing = failing_modules(output)
    if not failing:
        return None, batch_seconds
    records = []
    for module in modules:
        if module in failing:
            records.append(run_module(module, timeout))
        else:
            records.append({"module": module, "status": "pass", "reason": "",
                            "seconds": None})
    return records, batch_seconds


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pattern", default="test_bci_*.py")
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--batch", action="store_true",
                        help="run all modules in one process and isolate only failures")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    modules = discover(args.pattern)
    if not modules:
        print(f"no tests matched {args.pattern}", file=sys.stderr)
        return 1
    batch_seconds = 0.0
    if args.batch:
        results, batch_seconds = run_batch(modules, args.timeout)
        if results is None:
            results = [run_module(module, args.timeout) for module in modules]
            batch_seconds = 0.0
    else:
        results = [run_module(module, args.timeout) for module in modules]
    if args.json:
        print(json.dumps({"pattern": args.pattern, "platform": sys.platform,
                          "batch": args.batch, "batch_seconds": batch_seconds,
                          "results": results}, indent=2, sort_keys=True))
    else:
        for row in results:
            suffix = f" ({row['reason']})" if row["reason"] else ""
            print(f"{row['status'].upper():<5} {row['module']}{suffix}")
        for row in results:
            if row["status"] == "fail" and row.get("output"):
                print(f"\n--- {row['module']} diagnostic ---")
                print(row["output"].rstrip())
        counts = {status: sum(1 for row in results if row["status"] == status)
                  for status in ("pass", "skip", "fail")}
        total = batch_seconds + sum(row["seconds"] or 0 for row in results)
        print(f"\nSummary: {counts['pass']} pass, {counts['skip']} skip, "
              f"{counts['fail']} fail in {total:.2f}s")
    return 0 if all(row["status"] != "fail" for row in results) else 1


if __name__ == "__main__":
    sys.exit(main())

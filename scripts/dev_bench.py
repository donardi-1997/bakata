#!/usr/bin/env python3
"""Repeatable local timings for Developer Toolkit operations.

Benchmarks use the same machine, checkout and warm caches so before/after
comparisons are meaningful. Results are written as JSON evidence and never
claim to replace Full CI timing.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import statistics
import subprocess
import sys
import time

import dev_common as common


def base_benchmarks():
    return {
        "doctor": [sys.executable, "scripts/dev_doctor.py", "--quiet"],
        "preflight": [sys.executable, "scripts/dev_domains.py", "preflight"],
        "dev-tests": [sys.executable, "scripts/bci_local_tests.py", "--pattern", "test_dev_*.py"],
        "bci-tests": [sys.executable, "scripts/bci_local_tests.py", "--pattern", "test_bci_*.py"],
        "slot-status": [sys.executable, "scripts/dev_slot.py", "status"],
        "eol-audit": [sys.executable, "-c",
                      "import sys;sys.path.insert(0,'scripts');import dev_common;"
                      "print(len(dev_common.tracked_crlf_files()))"],
    }


def compose_benchmark(root=None):
    try:
        import dev_sandbox
        if not dev_sandbox.env_path("control", root).exists():
            return None
        return dev_sandbox.compose_argv("control", ["config", "--quiet"], root=root)
    except (ImportError, OSError, ValueError):
        return None


def available_benchmarks(names=None, root=None):
    benchmarks = base_benchmarks()
    compose = compose_benchmark(root)
    if compose:
        benchmarks["compose-config"] = compose
    if names:
        unknown = sorted(set(names) - set(benchmarks))
        if unknown:
            raise ValueError("unknown benchmark(s): " + ", ".join(unknown))
        benchmarks = {name: benchmarks[name] for name in names}
    return benchmarks


def measure(command, repeat=1, timeout=900):
    runs = []
    returncodes = []
    for _ in range(max(1, int(repeat))):
        started = time.perf_counter()
        result = subprocess.run(
            command, cwd=str(common.ROOT), stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=timeout,
        )
        runs.append(round(time.perf_counter() - started, 3))
        returncodes.append(result.returncode)
    return {
        "command": command,
        "runs": runs,
        "median": round(statistics.median(runs), 3),
        "min": min(runs),
        "max": max(runs),
        "returncodes": returncodes,
    }


def run_benchmarks(names=None, repeat=1, root=None):
    return {
        name: measure(command, repeat=repeat)
        for name, command in available_benchmarks(names, root).items()
    }


def compare(baseline, current):
    rows = []
    for name in sorted(current):
        if name not in baseline:
            continue
        before = baseline[name].get("median")
        after = current[name].get("median")
        if not isinstance(before, (int, float)) or not isinstance(after, (int, float)):
            continue
        delta = round(after - before, 3)
        percent = round((delta / before) * 100, 1) if before else 0.0
        rows.append({"name": name, "before": before, "after": after,
                     "delta": delta, "percent": percent})
    return rows


def render_table(rows):
    lines = [f"{'benchmark':<18} {'before':>9} {'after':>9} {'delta':>9} {'percent':>9}"]
    for row in rows:
        lines.append(
            f"{row['name']:<18} {row['before']:>8.2f}s {row['after']:>8.2f}s "
            f"{row['delta']:>+8.2f}s {row['percent']:>+8.1f}%"
        )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", default="local")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--only", action="append", metavar="NAME")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--baseline", type=Path, help="write results to this baseline file too")
    parser.add_argument("--compare", type=Path, help="compare against a saved baseline")
    args = parser.parse_args(argv)

    if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", args.label):
        print("label must match [A-Za-z0-9._-]{1,40}", file=sys.stderr)
        return 2
    try:
        benchmarks = available_benchmarks(args.only)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.list:
        for name, command in benchmarks.items():
            print(f"{name:<18} {' '.join(command)}")
        return 0

    results = {name: measure(command, repeat=args.repeat) for name, command in benchmarks.items()}
    payload = {
        "schema": "bakata.dev.bench.v1",
        "generated_at": common.utc_now(),
        "label": args.label,
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "git_sha": common.run_capture(["git", "rev-parse", "HEAD"], timeout=30)["stdout"],
        "results": results,
    }
    path = common.evidence_root() / f"bench-{common.utc_now().replace(':', '')}-{args.label}.json"
    common.write_json(path, payload)
    if args.baseline:
        common.write_json(args.baseline, payload)
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for name, row in results.items():
            print(f"{name:<18} median {row['median']:>7.3f}s  runs={row['runs']}  rc={row['returncodes']}")
        if args.compare:
            baseline = json.loads(args.compare.read_text(encoding="utf-8"))
            print()
            print(render_table(compare(baseline.get("results", {}), results)))
        print(f"\nevidence: {path}")
    return 0 if all(code == 0 for row in results.values() for code in row["returncodes"]) else 1


if __name__ == "__main__":
    sys.exit(main())

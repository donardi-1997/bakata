#!/usr/bin/env python3
"""Sanitized local phase timings; no billing or full-suite equivalence claim."""
import argparse
import json
from pathlib import Path
import re
import sys

PHASES = ("intelligence_image", "intelligence_reuse", "clean_bootstrap",
          "snapshot", "restore_a", "restore_b", "browser_a", "browser_b", "isolation")


def report(text):
    rows = []
    seen = set()
    for line in text.splitlines():
        fields = line.split("\t")
        if len(fields) != 3:
            raise ValueError("invalid timing row")
        phase, elapsed, status = fields
        if phase not in PHASES or phase in seen or not re.fullmatch(r"\d{1,5}", elapsed):
            raise ValueError("unexpected phase or duration")
        if status not in ("success", "failure"):
            raise ValueError("invalid phase status")
        seen.add(phase)
        rows.append({"phase": phase, "seconds": int(elapsed), "status": status})
    complete = seen == set(PHASES) and all(row["status"] == "success" for row in rows)
    return {"scope": "BTH synthetic pilot; not full legacy CI or billed minutes",
            "complete": complete, "phases": rows,
            "sum_phase_seconds": sum(row["seconds"] for row in rows),
            "missing": sorted(set(PHASES) - seen)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("timings", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--mode", choices=("sequential", "parallel"), required=True)
    parser.add_argument("--wall-seconds", type=int, required=True)
    parser.add_argument("--sha", required=True)
    args = parser.parse_args()
    try:
        if args.wall_seconds < 0 or not re.fullmatch(r"[0-9a-f]{40}", args.sha):
            raise ValueError("invalid run metadata")
        text = "\n".join(p.read_text(encoding="utf-8").strip() for p in sorted(args.timings.glob("*.tsv"))) if args.timings.is_dir() else args.timings.read_text(encoding="utf-8")
        result = report(text)
        result.update(mode=args.mode, wall_seconds=args.wall_seconds, sha=args.sha,
                      measurement="elapsed pilot before cleanup; excludes browser setup")
        args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError) as exc:
        print("BTH report rejected: " + str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())

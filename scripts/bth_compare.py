#!/usr/bin/env python3
"""Compare same-SHA BTH pilot reports; not full Foundation or billed minutes."""
import argparse
import json
from pathlib import Path
import sys
from bth_report import PHASES

def compare(seq, par, order="sequential-first"):
    if order not in ("sequential-first", "parallel-first"):
        raise ValueError("unknown comparison order")
    for row, mode in ((seq, "sequential"), (par, "parallel")):
        if row.get("mode") != mode or row.get("complete") is not True or row.get("missing") != []:
            raise ValueError("incomplete or wrong-mode report")
        phases = row.get("phases", [])
        if len(phases) != len(PHASES) or {p.get("phase") for p in phases} != set(PHASES) or any(p.get("status") != "success" for p in phases):
            raise ValueError("phase coverage mismatch")
        if type(row.get("wall_seconds")) is not int or row["wall_seconds"] <= 0:
            raise ValueError("invalid wall time")
    if not seq.get("sha") or seq["sha"] != par.get("sha"):
        raise ValueError("different source revisions")
    s, p = seq["wall_seconds"], par["wall_seconds"]
    return {"scope":"same-SHA BTH pilot, not full Foundation",
            "sequential_seconds":s, "parallel_seconds":p, "saved_seconds":s-p,
            "reduction_pct":round(100*(s-p)/s,2),
            "sha":seq["sha"], "order":order,
            "caveat":"Both modes run on the same runner in the recorded order; cache warming may bias comparison."}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sequential",type=Path)
    parser.add_argument("parallel",type=Path)
    parser.add_argument("--order",choices=("sequential-first","parallel-first"),default="sequential-first")
    args=parser.parse_args()
    try:
        print(json.dumps(compare(json.loads(args.sequential.read_text()),json.loads(args.parallel.read_text()),args.order),indent=2))
    except (OSError,ValueError,KeyError,TypeError) as exc:
        print("BTH benchmark rejected: "+str(exc),file=sys.stderr)
        return 1
    return 0

if __name__=="__main__":
    sys.exit(main())

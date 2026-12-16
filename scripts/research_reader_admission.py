#!/usr/bin/env python3
"""Install or re-admit the reader against the live host and composite runtime.

Root only. Reads a root-only admission record, verifies the exact host record,
the bakata-composite-runtime-v1 manifest and the inactive census release
receipt, then publishes idempotently. A migration appends the previous
admission to the versioned history; it never overwrites a revision.
"""
import argparse
import json
import os
from pathlib import Path
import time

from intelligence.reader_admission import RECORD, install, read


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--admission", required=True, type=Path)
    parser.add_argument("--record", type=Path, default=RECORD)
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("Exact root production host required")
    if not args.admission.is_absolute() or not args.record.is_absolute():
        raise SystemExit("Absolute admission paths required")
    result = install(read(args.admission), now=int(time.time()),
                     path=args.record, replace=args.replace)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()

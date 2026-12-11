#!/usr/bin/env python3
"""Install or migrate the reviewed production host identity. Root only.

The approval file is a root-only administrative record. A missing or
different existing record fails closed unless an explicit migration is
requested; the previous record is archived, never overwritten.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

from intelligence.production_host import RECORD, install, read_approval


def observed_addresses():
    output = subprocess.check_output(["/usr/bin/hostname", "-I"], timeout=5)
    return tuple(output.decode().split())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approval", required=True, type=Path)
    parser.add_argument("--record", type=Path, default=RECORD)
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("Exact root production host required")
    if not args.approval.is_absolute() or not args.record.is_absolute():
        raise SystemExit("Absolute admission paths required")
    result = install(read_approval(args.approval), now=int(time.time()),
                     path=args.record, replace=args.replace,
                     observed_addresses=observed_addresses())
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()

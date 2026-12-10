#!/usr/bin/env python3
"""Write the sanitized BAB aggregate for Control and optionally upload it.

The aggregate never contains message bodies, secrets, PII, sensitive paths or
commands. S3 upload is dry-run unless --apply is given; this repository does
not publish to AWS or change IAM.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

import bab
import dev_common as common


def upload_command(local_path, s3_uri):
    value = str(s3_uri or "")
    if not value.startswith("s3://") or len(value) <= len("s3://"):
        raise ValueError("S3 URI must look like s3://bucket/key")
    return ["aws", "s3", "cp", str(local_path), value]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="BAB root")
    parser.add_argument("--output", type=Path, required=True, help="local aggregate JSON")
    parser.add_argument("--active-sessions", type=Path,
                        help="optional JSON map agent -> {session_id, active}")
    parser.add_argument("--s3-uri", help="destination like s3://bucket/key (dry-run)")
    parser.add_argument("--extended", action="store_true",
                        help="include pending triage indicators (proposed v1.1)")
    parser.add_argument("--apply", action="store_true", help="actually run the aws upload")
    args = parser.parse_args(argv)

    root = bab.resolve_root(args.root)
    active = {}
    errors = []
    if args.active_sessions:
        try:
            active = json.loads(args.active_sessions.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append("active-sessions: " + str(exc))
    payload = bab.aggregate(root, active_sessions=active, extended=args.extended)
    common.write_json(args.output, payload)
    report = {
        "schema": payload["schema"],
        "output": str(args.output),
        "generated_at": payload["generated_at"],
        "source_digest": payload["source_digest"],
        "counts": payload["counts"],
        "errors": errors,
    }
    if args.s3_uri:
        try:
            command = upload_command(args.output, args.s3_uri)
        except ValueError as exc:
            print(f"collector failed: {exc}", file=sys.stderr)
            return 2
        if args.apply:
            process = subprocess.run(command)
            report["upload"] = {"command": command, "returncode": process.returncode}
            if process.returncode:
                print(json.dumps(report, indent=2, sort_keys=True))
                return process.returncode
        else:
            report["upload"] = {"command": command, "dry_run": True}
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

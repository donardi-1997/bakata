#!/usr/bin/env python3
"""Build a deterministic, dependency-free Lambda zip from BBA and Intelligence."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[3]
SOURCE_MAP = (
    (ROOT / "services" / "bba" / "bba_runtime", "bba_runtime"),
    (ROOT / "services" / "intelligence" / "intelligence", "intelligence"),
)
FIXED_TIME = (2020, 1, 1, 0, 0, 0)
FORBIDDEN_RUNTIME_IDS = (b"gpt-6-luna", b"ergo")


def files_to_package():
    rows = []
    for source, package in SOURCE_MAP:
        if not source.is_dir():
            raise ValueError("Lambda package source is missing.")
        for path in sorted(source.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            relative = path.relative_to(source)
            archive_name = (Path(package) / relative).as_posix()
            data = path.read_bytes()
            if any(token in data.lower() for token in FORBIDDEN_RUNTIME_IDS):
                raise ValueError("Unapproved model fallback detected in runtime source.")
            rows.append((archive_name, data))
    if not rows:
        raise ValueError("Lambda package contains no Python source files.")
    return sorted(rows, key=lambda row: row[0])


def build(output: Path) -> dict:
    rows = files_to_package()
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in rows:
            info = zipfile.ZipInfo(name, date_time=FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100644 & 0xFFFF) << 16
            info.create_system = 3
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise RuntimeError("Unable to hash Lambda artifact.")
    return {
        "schema": "bakata-bba-lambda-artifact-v1",
        "sha256": digest,
        "size_bytes": output.stat().st_size,
        "file_count": len(rows),
        "archive": str(output),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "services" / "bba" / "dist" / "bba-runtime.zip",
    )
    args = parser.parse_args(argv)
    try:
        print(json.dumps(build(args.output.resolve()), sort_keys=True))
    except (OSError, ValueError, zipfile.BadZipFile):
        parser.exit(1, "BBA Lambda package build failed closed.\n")


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""In-place, backed-up hotfix for the Dropify category filter.

Operates on a copy of the deployed plugin tree (for PROD, copy the two files
out with ``docker cp``, patch here, then copy them back with the printed
manifest). It never touches wp-config or any other file, verifies the exact
upstream context, is idempotent and can roll back from the backup with hash
verification.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time

MODEL = Path("clasess/models/ProductsModel.php")
LISTING = Path("clasess/tables/Product_List.php")
OLD_MODEL = "$data['category'] = $category_filter;"
NEW_MODEL = "$data['category'] = array((string) $category_filter);"
OLD_LIST = "$category_filter = isset($_GET['category_filters']) ?  $_GET['category_filters'] : '';"
NEW_LIST = "$category_filter = isset($_GET['category_filter']) ? $_GET['category_filter'] : '';"
MANIFEST = "hotfix-manifest.json"
SCHEMA = "bakata-dropify-category-hotfix-v1"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _destination_metadata(path):
    try:
        result = Path(path).stat()
    except OSError:
        return 0o644, None, None
    return (stat.S_IMODE(result.st_mode), getattr(result, "st_uid", None),
            getattr(result, "st_gid", None))


def _apply_metadata(path, mode, uid, gid):
    if uid is not None and gid is not None:
        try:
            os.chown(path, uid, gid)
        except PermissionError:
            pass
        except (AttributeError, NotImplementedError, OSError):
            # os.chown may be unavailable (e.g. Windows); ownership is best-effort.
            pass
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _create_temp_like(destination, data):
    destination = Path(destination)
    mode, uid, gid = _destination_metadata(destination)
    temporary = destination.with_name("." + destination.name + ".tmp-" + str(os.getpid()))
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _apply_metadata(temporary, mode, uid, gid)
    except BaseException:
        if temporary.exists():
            temporary.unlink()
        raise
    return temporary


def _write_atomic(path, data):
    path = Path(path)
    temporary = _create_temp_like(path, data)
    try:
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def inspect(root):
    root = Path(root)
    model, listing = root / MODEL, root / LISTING
    if not model.is_file() or not listing.is_file():
        raise ValueError(f"plugin tree not found under {root}")
    model_text = model.read_text(encoding="utf-8")
    listing_text = listing.read_text(encoding="utf-8")
    if NEW_MODEL in model_text and NEW_LIST in listing_text:
        return {"status": "already-applied", "root": str(root),
                "model_sha256": digest(model), "listing_sha256": digest(listing)}
    model_count = model_text.count(OLD_MODEL)
    listing_count = listing_text.count(OLD_LIST)
    if model_count != 1:
        raise ValueError(f"unexpected ProductsModel context ({model_count} matches)")
    if listing_count != 1:
        raise ValueError(f"unexpected Product_List context ({listing_count} matches)")
    return {"status": "ready", "root": str(root),
            "model_sha256": digest(model), "listing_sha256": digest(listing)}


def _php_lint(path):
    php = shutil.which("php")
    if not php:
        return "skipped (php not found)"
    result = subprocess.run([php, "-l", str(path)], capture_output=True, text=True)
    if result.returncode:
        raise ValueError(f"PHP lint failed for {path}: {result.stdout} {result.stderr}")
    return "passed"


def apply_patch(root, backup_dir=None, lint=True):
    info = inspect(root)
    if info["status"] == "already-applied":
        return info
    root = Path(root)
    model, listing = root / MODEL, root / LISTING
    patched_model = model.read_text(encoding="utf-8").replace(OLD_MODEL, NEW_MODEL, 1).encode("utf-8")
    patched_listing = listing.read_text(encoding="utf-8").replace(OLD_LIST, NEW_LIST, 1).encode("utf-8")
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup = Path(backup_dir) if backup_dir else root.parent / "bab-backups" / f"dropify-{stamp}"
    backup.mkdir(parents=True, exist_ok=False)
    shutil.copy2(model, backup / "ProductsModel.php")
    shutil.copy2(listing, backup / "Product_List.php")
    before = {"ProductsModel.php": digest(model), "Product_List.php": digest(listing)}
    for name, expected in before.items():
        if digest(backup / name) != expected:
            raise ValueError(f"backup checksum mismatch for {name}")
    # Manifest (with verified backups) must reach disk BEFORE any destination
    # mutation, so a death or lint failure mid-way still allows rollback.
    manifest = {
        "schema": SCHEMA,
        "status": "prepared",
        "root": str(root),
        "backup": str(backup),
        "created_at": stamp,
        "before": before,
        "after": None,
        "php_lint": {"ProductsModel.php": "pending", "Product_List.php": "pending"},
    }
    _write_atomic(backup / MANIFEST,
                  (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    # Lint the patched bytes on temp files in the destination directories;
    # only a clean lint (or lint disabled) may replace the real files.
    temporary_model = temporary_listing = None
    try:
        temporary_model = _create_temp_like(model, patched_model)
        temporary_listing = _create_temp_like(listing, patched_listing)
        if lint:
            lint_model = _php_lint(temporary_model)
            lint_listing = _php_lint(temporary_listing)
        else:
            lint_model = lint_listing = "skipped"
        os.replace(temporary_model, model)
        os.replace(temporary_listing, listing)
    finally:
        for temporary in (temporary_model, temporary_listing):
            if temporary is not None and temporary.exists():
                temporary.unlink()
    after = {"ProductsModel.php": digest(model), "Product_List.php": digest(listing)}
    manifest.update({
        "status": "applied",
        "after": after,
        "php_lint": {"ProductsModel.php": lint_model, "Product_List.php": lint_listing},
    })
    _write_atomic(backup / MANIFEST,
                  (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return {"status": "applied", **manifest}


def rollback(backup):
    backup = Path(backup)
    manifest = json.loads((backup / MANIFEST).read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA:
        raise ValueError("unsupported hotfix manifest")
    before = manifest.get("before")
    if not isinstance(before, dict) or "root" not in manifest:
        raise ValueError("unsupported hotfix manifest")
    root = Path(manifest["root"])
    entries = (("ProductsModel.php", MODEL), ("Product_List.php", LISTING))
    # Verify every backup against the manifest before mutating anything.
    for name, _relative in entries:
        if name not in before:
            raise ValueError(f"missing before hash for {name} in manifest")
        if digest(backup / name) != before[name]:
            raise ValueError(f"backup checksum mismatch for {name}")
    restored = {}
    for name, relative in entries:
        _write_atomic(root / relative, (backup / name).read_bytes())
        restored[name] = digest(root / relative)
        if restored[name] != before[name]:
            raise ValueError(f"rollback verification failed for {name}")
    return {"status": "rolled-back", "root": str(root), "restored": restored}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="plugin tree to patch")
    parser.add_argument("--json", action="store_true")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "apply"):
        command = subparsers.add_parser(name)
        command.add_argument("--root", type=Path, required=True)
        if name == "apply":
            command.add_argument("--backup-dir", type=Path)
            command.add_argument("--no-lint", action="store_true")
    rollback_parser = subparsers.add_parser("rollback")
    rollback_parser.add_argument("--backup", type=Path, required=True)

    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            result = inspect(args.root)
        elif args.command == "apply":
            result = apply_patch(args.root, args.backup_dir, lint=not args.no_lint)
        else:
            result = rollback(args.backup)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"hotfix failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

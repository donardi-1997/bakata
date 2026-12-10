#!/usr/bin/env python3
"""Centralized, repository-scoped caches for local agents and toolchains.

Every cache lives under ``.cache/bakata`` by default (override with
``BAKATA_CACHE_DIR``), so concurrent worktrees and agents share downloads
instead of duplicating them in per-tool homes. Docker images and build layers
are intentionally not redirected: they are already shared by the daemon.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import time

import dev_common as common

CACHE_NAMES = ("uv", "pip", "npm", "composer", "playwright", "xdg", "tmp")
ENVIRONMENT_KEYS = {
    "uv": {"UV_CACHE_DIR": "uv"},
    "pip": {"PIP_CACHE_DIR": "pip"},
    "npm": {"npm_config_cache": "npm"},
    "composer": {"COMPOSER_CACHE_DIR": "composer"},
    "playwright": {"PLAYWRIGHT_BROWSERS_PATH": "playwright"},
    "xdg": {"XDG_CACHE_HOME": "xdg"},
    "tmp": {"TMPDIR": "tmp", "TEMP": "tmp", "TMP": "tmp"},
}


def layout(root=None):
    root = Path(root) if root is not None else common.cache_root()
    return {name: root / name for name in CACHE_NAMES}


def ensure(root=None):
    directories = layout(root)
    for directory in directories.values():
        directory.mkdir(parents=True, exist_ok=True)
    return directories


def environment(root=None, include_temp=True):
    directories = ensure(root)
    values = {}
    for entry in ENVIRONMENT_KEYS.values():
        for key, name in entry.items():
            if key in {"TMPDIR", "TEMP", "TMP"} and not include_temp:
                continue
            values[key] = str(directories[name])
    return values


def directory_stats(path):
    files = 0
    size = 0
    path = Path(path)
    if not path.exists():
        return {"files": 0, "bytes": 0}
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            entries = os.scandir(current)
        except OSError:
            continue
        with entries:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        files += 1
                        size += entry.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
    return {"files": files, "bytes": size}


def stats(root=None):
    root = Path(root) if root is not None else common.cache_root()
    report = {}
    for name, directory in layout(root).items():
        report[name] = {"path": str(directory), **directory_stats(directory)}
    report["total"] = {
        "path": str(root),
        "files": sum(item["files"] for item in report.values()),
        "bytes": sum(item["bytes"] for item in report.values()),
    }
    return report


def _assert_prunable(root):
    root = Path(root).resolve()
    if root == Path(root.anchor) or root.parent == root or len(root.parts) < 3:
        raise ValueError(f"refusing to prune unsafe cache root: {root}")
    if root == Path.home().resolve():
        raise ValueError("refusing to prune the home directory")
    return root


def planned_prune(root=None, days=30, clean=False):
    """Files that prune would remove; never deletes anything."""
    root = _assert_prunable(Path(root) if root is not None else common.cache_root())
    cutoff = time.time() - int(days) * 86400
    planned = []
    for directory in layout(root).values():
        if not directory.exists():
            continue
        for current, _dirs, names in os.walk(directory):
            for name in names:
                candidate = Path(current) / name
                try:
                    if not clean and candidate.stat().st_mtime >= cutoff:
                        continue
                    planned.append(candidate)
                except OSError:
                    continue
    return sorted(planned)


def prune(root=None, days=30, clean=False, dry_run=False):
    """Delete cache files older than ``days`` (or all with ``clean``).

    ``dry_run`` returns the same paths without deleting them.
    """
    planned = planned_prune(root, days, clean)
    if dry_run:
        return [str(candidate) for candidate in planned]
    removed = []
    for candidate in planned:
        try:
            candidate.unlink()
            removed.append(str(candidate))
        except OSError:
            continue
    root = _assert_prunable(Path(root) if root is not None else common.cache_root())
    for directory in layout(root).values():
        for current, _dirs, _names in os.walk(directory, topdown=False):
            try:
                Path(current).rmdir()
            except OSError:
                pass
    return removed


def render_human(report):
    lines = ["Bakatá cache layout"]
    for name in CACHE_NAMES + ("total",):
        item = report[name]
        lines.append(
            f"  {name:<11} {common.human_bytes(item['bytes']):>10}  "
            f"{item['files']:>6} files  {item['path']}"
        )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ensure", action="store_true", help="create the cache directories")
    parser.add_argument("--shell", choices=("powershell", "bash", "json"),
                        help="print environment exports for a shell")
    parser.add_argument("--stats", action="store_true", help="print cache usage")
    parser.add_argument("--json", action="store_true", help="JSON output for --stats")
    parser.add_argument("--prune-days", type=int, metavar="N",
                        help="delete cache files older than N days")
    parser.add_argument("--clean", action="store_true", help="delete every cached file")
    parser.add_argument("--yes", action="store_true", help="confirm destructive pruning")
    parser.add_argument("--no-temp", action="store_true",
                        help="do not redirect TMPDIR/TEMP/TMP")
    args = parser.parse_args(argv)

    try:
        if args.clean or args.prune_days is not None:
            if not args.yes:
                print("refusing to delete cache files without --yes", file=sys.stderr)
                return 2
            removed = prune(days=args.prune_days or 0, clean=args.clean)
            print(json.dumps({"removed": len(removed)}, indent=2))
            return 0
        if args.shell:
            common.print_env_exports(environment(include_temp=not args.no_temp), args.shell)
            return 0
        ensure()
        if args.stats or args.json:
            report = stats()
            print(json.dumps(report, indent=2, sort_keys=True) if args.json else render_human(report))
            return 0
        report = stats()
        print(render_human(report))
        return 0
    except (OSError, ValueError) as exc:
        print(f"cache command failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Read-only audit of Developer Toolkit adoption across all worktrees.

Reports, per worktree: branch/SHA, commits behind main, how many toolkit
modules are present, OpenCode skills, initialized sandboxes, shared-cache and
evidence directories. It never writes to another agent's checkout.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import dev_common as common
import dev_sandbox

TOOLKIT_FILES = (
    "scripts/dev_doctor.py",
    "scripts/dev_slot.py",
    "scripts/dev_sandbox.py",
    "scripts/dev_inventory.py",
    "scripts/dev_e2e.py",
)
SKILLS = Path(".opencode") / "skills"


def _git(path, *args):
    result = common.run_capture(["git", "-C", str(path), *args], timeout=30)
    return result["stdout"] if result["returncode"] == 0 else ""


def inspect_worktree(path):
    path = Path(path)
    row = {
        "path": str(path),
        "exists": path.is_dir(),
        "branch": None,
        "head": None,
        "behind_main": None,
        "toolkit_files": 0,
        "skills": [],
        "sandboxes": [],
        "cache": False,
        "evidence": False,
    }
    if not row["exists"]:
        return row
    row["branch"] = _git(path, "branch", "--show-current") or "detached"
    row["head"] = _git(path, "rev-parse", "HEAD") or None
    behind = _git(path, "rev-list", "--count", "HEAD..origin/main")
    row["behind_main"] = int(behind) if behind.isdigit() else None
    row["toolkit_files"] = sum(1 for relative in TOOLKIT_FILES if (path / relative).is_file())
    skills = path / SKILLS
    if skills.is_dir():
        row["skills"] = sorted(
            directory.name for directory in skills.iterdir()
            if (directory / "SKILL.md").is_file()
        )
    sandbox_root = path / ".sandbox"
    if sandbox_root.is_dir():
        row["sandboxes"] = sorted(
            directory.name for directory in sandbox_root.iterdir()
            if (directory / ".env").exists()
        )
    row["cache"] = (path / ".cache" / "bakata").is_dir()
    row["evidence"] = (path / "qa" / "reports" / "dev-toolkit").is_dir()
    return row


def adoption_level(row):
    if not row["exists"]:
        return "missing-worktree"
    if row["toolkit_files"] == 0:
        return "not-installed"
    if row["toolkit_files"] < len(TOOLKIT_FILES):
        return "outdated"
    if row["sandboxes"] or row["evidence"]:
        return "active"
    return "available"


def summarize(rows):
    counts = {}
    for row in rows:
        level = adoption_level(row)
        counts[level] = counts.get(level, 0) + 1
    return counts


def worktree_paths(root=common.ROOT):
    result = common.run_capture(["git", "worktree", "list", "--porcelain"], cwd=root, timeout=60)
    if result["returncode"] != 0:
        raise RuntimeError(result["stderr"] or "git worktree list failed")
    return [entry["path"] for entry in dev_sandbox.parse_worktrees(result["stdout"])]


def report(root=common.ROOT, filters=()):
    rows = [inspect_worktree(path) for path in worktree_paths(root)]
    if filters:
        rows = [
            row for row in rows
            if any(needle.casefold() in row["path"].casefold() for needle in filters)
        ]
    return {"schema": "bakata.dev.adoption.v1", "generated_at": common.utc_now(),
            "root": str(root), "worktrees": rows, "summary": summarize(rows)}


def render(payload):
    lines = ["Developer Toolkit adoption", ""]
    lines.append(f"{'worktree':<48} {'branch':<38} {'level':<15} {'behind':>6} "
                 f"{'skills':>6} {'sandboxes':>9}")
    for row in payload["worktrees"]:
        name = Path(row["path"]).name[:47]
        branch = (row["branch"] or "?")[:37]
        behind = "-" if row["behind_main"] is None else str(row["behind_main"])
        lines.append(
            f"{name:<48} {branch:<38} {adoption_level(row):<15} {behind:>6} "
            f"{len(row['skills']):>6} {len(row['sandboxes']):>9}"
        )
    lines += ["", "Summary: " + ", ".join(
        f"{key}={value}" for key, value in sorted(payload["summary"].items()))]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--path", action="append", default=[], metavar="SUBSTRING",
                        help="only worktrees whose path contains this text")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        payload = report(filters=args.path)
    except (OSError, RuntimeError) as exc:
        print(f"adoption audit failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(payload, indent=2, sort_keys=True) if args.json else render(payload))
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Safe, read-only inventory of worktrees, branches, sandboxes and disk usage.

Reports pending changes, stale/locked git state, orphaned sandbox projects and
reclaimable Docker/cache space. Cleanup is dry-run by default and can only
remove files inside the Bakatá cache; branches and worktrees are never deleted.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import time

import dev_cache
import dev_common as common
import dev_sandbox
import dev_slot

PROJECT = re.compile(r"^bakata-sbx-([a-z0-9]{4,12})-(control|intelligence|prod)$")
SIZE = re.compile(r"([0-9.]+)\s*([kmgtp]?i?b)", re.IGNORECASE)
MULTIPLIERS = {
    "b": 1,
    "kb": 1000, "kib": 1024,
    "mb": 1000 ** 2, "mib": 1024 ** 2,
    "gb": 1000 ** 3, "gib": 1024 ** 3,
    "tb": 1000 ** 4, "tib": 1024 ** 4,
    "pb": 1000 ** 5, "pib": 1024 ** 5,
}
LOCK_NAMES = ("index.lock", "HEAD.lock", "config.lock", "packed-refs.lock")


def human_size_to_bytes(text):
    match = SIZE.search(text or "")
    if not match:
        return 0
    return int(round(float(match.group(1)) * MULTIPLIERS.get(match.group(2).lower(), 1)))


def parse_docker_df(rows):
    report = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("Type"), str):
            continue
        report[row["Type"]] = {
            "size": row.get("Size", ""),
            "reclaimable": row.get("Reclaimable", ""),
            "active": row.get("Active"),
            "total_count": row.get("TotalCount"),
            "size_bytes": human_size_to_bytes(row.get("Size", "")),
            "reclaimable_bytes": human_size_to_bytes(row.get("Reclaimable", "")),
        }
    return report


def docker_space(runner=None):
    runner = runner or common.run_capture
    result = runner(["docker", "system", "df", "--format", "json"], timeout=60)
    if result["returncode"] != 0:
        return {}
    rows = []
    for line in result["stdout"].splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return parse_docker_df(rows)


def sandbox_project(name):
    match = PROJECT.fullmatch(name or "")
    if not match:
        return None
    return {"instance": match.group(1), "environment": match.group(2)}


def docker_resources(runner=None):
    runner = runner or common.run_capture
    containers = runner(
        ["docker", "ps", "-a", "--format",
         '{{.Label "com.docker.compose.project"}}|{{.Names}}|{{.State}}'],
        timeout=60,
    )
    volumes = runner(
        ["docker", "volume", "ls", "--format",
         '{{.Name}}|{{.Label "com.docker.compose.project"}}'],
        timeout=60,
    )
    projects = {}
    if containers["returncode"] == 0:
        for line in containers["stdout"].splitlines():
            project, _, rest = line.partition("|")
            name, _, state = rest.partition("|")
            if not project:
                continue
            projects.setdefault(project, {"containers": [], "volumes": []})["containers"].append(
                {"name": name, "state": state})
    if volumes["returncode"] == 0:
        for line in volumes["stdout"].splitlines():
            name, _, project = line.partition("|")
            if not project:
                continue
            projects.setdefault(project, {"containers": [], "volumes": []})["volumes"].append(name)
    return projects


def sandbox_rows(worktrees, projects):
    known = {row["instance"] for row in worktrees}
    rows = []
    for project, data in sorted(projects.items()):
        parsed = sandbox_project(project)
        if not parsed:
            continue
        running = [item for item in data["containers"] if item["state"] == "running"]
        rows.append({
            **parsed,
            "project": project,
            "containers": len(data["containers"]),
            "running": len(running),
            "volumes": len(data["volumes"]),
            "orphaned": parsed["instance"] not in known,
        })
    return rows


def docker_plan(rows):
    """Dry-run suggestions only: never executes Docker commands."""
    plan = []
    for row in rows:
        action = None
        if row["orphaned"] and row["running"]:
            action = "inspect: orphaned project still has running containers"
        elif row["orphaned"] and (row["containers"] or row["volumes"]):
            action = (f"docker compose -p {row['project']} down --volumes "
                      "# only after confirming no agent owns it")
        plan.append({
            "project": row["project"],
            "instance": row["instance"],
            "environment": row["environment"],
            "orphaned": row["orphaned"],
            "running": row["running"],
            "containers": row["containers"],
            "volumes": row["volumes"],
            "action": action,
        })
    return plan


def cleanup_targets(rows, requested, allow_owned=False):
    """Validate explicitly requested projects before any destructive command."""
    by_project = {row["project"]: row for row in rows}
    targets = []
    refused = []
    for project in requested:
        row = by_project.get(project)
        if row is None:
            refused.append({"project": project, "reason": "unknown sandbox project"})
        elif row["running"]:
            refused.append({"project": project, "reason": "project has running containers"})
        elif not row["orphaned"] and not allow_owned:
            refused.append({
                "project": project,
                "reason": "project belongs to an existing worktree (use --allow-owned)",
            })
        else:
            targets.append(row)
    return targets, refused


def docker_cleanup(project, runner=None):
    """Tear down exactly one Compose project; never prunes shared resources."""
    runner = runner or common.run_capture
    command = ["docker", "compose", "-p", project, "down", "--volumes"]
    result = runner(command, timeout=300)
    return {
        "project": project,
        "command": command,
        "returncode": result["returncode"],
        "stdout": result["stdout"],
        "stderr": result["stderr"],
    }


def git_dir(path):
    dotgit = Path(path) / ".git"
    if dotgit.is_dir():
        return dotgit
    if dotgit.is_file():
        try:
            text = dotgit.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        for line in text.splitlines():
            if line.startswith("gitdir:"):
                target = line.split(":", 1)[1].strip()
                candidate = Path(target)
                if not candidate.is_absolute():
                    candidate = (Path(path) / candidate).resolve()
                return candidate
    return None


def git_lock_rows(worktrees, stale_minutes=15, now=None):
    rows = []
    now_ts = now or time.time()
    for worktree in worktrees:
        directory = git_dir(worktree["path"])
        if directory is None:
            continue
        candidates = {directory / name for name in LOCK_NAMES}
        common_file = directory / "commondir"
        try:
            if common_file.exists():
                common_dir = (directory / common_file.read_text(encoding="utf-8").strip()).resolve()
                candidates |= {common_dir / name for name in LOCK_NAMES}
        except OSError:
            pass
        for candidate in sorted(candidates):
            if not candidate.exists():
                continue
            try:
                age_minutes = (now_ts - candidate.stat().st_mtime) / 60
            except OSError:
                continue
            rows.append({
                "path": str(candidate),
                "worktree": worktree["path"],
                "age_minutes": round(age_minutes, 1),
                "stale": age_minutes >= stale_minutes,
            })
    return rows


def worktree_rows(root=common.ROOT, runner=None, include_dirty=True, jobs=8):
    from concurrent.futures import ThreadPoolExecutor

    runner = runner or common.run_capture
    result = runner(["git", "worktree", "list", "--porcelain"], cwd=root, timeout=60)
    if result["returncode"] != 0:
        raise RuntimeError(result["stderr"] or "git worktree list failed")
    rows = []
    for entry in dev_sandbox.parse_worktrees(result["stdout"]):
        path = Path(entry["path"])
        row = {
            "path": str(path),
            "branch": entry.get("branch") or "detached",
            "head": entry.get("head"),
            "exists": path.exists(),
            "locked": bool(entry.get("locked")),
            "prunable": bool(entry.get("prunable")),
            "instance": dev_sandbox.instance_id(path / ".sandbox"),
            "dirty": None,
            "sandboxes": [],
        }
        sandbox_root = path / ".sandbox"
        if sandbox_root.is_dir():
            row["sandboxes"] = sorted(
                directory.name for directory in sandbox_root.iterdir()
                if directory.is_dir() and (directory / ".env").exists()
            )
        rows.append(row)
    candidates = [row for row in rows if row["exists"]]
    if include_dirty and candidates:
        def dirty(path):
            # --no-optional-locks keeps this strictly read-only for other agents.
            status = runner(
                ["git", "--no-optional-locks", "-C", path, "status", "--porcelain"],
                timeout=30,
            )
            return len(status["stdout"].splitlines()) if status["returncode"] == 0 else None

        with ThreadPoolExecutor(max_workers=max(1, min(int(jobs), 32))) as pool:
            counts = list(pool.map(lambda row: dirty(row["path"]), candidates))
        for row, count in zip(candidates, counts):
            row["dirty"] = count
    return rows


def branch_rows(runner=None, main_ref="origin/main", stale_days=90, now=None):
    runner = runner or common.run_capture
    refs = runner(
        ["git", "for-each-ref", "refs/heads", "--format",
         "%(refname:short)|%(objectname)|%(committerdate:unix)|%(upstream:track)"],
        timeout=60,
    )
    if refs["returncode"] != 0:
        raise RuntimeError(refs["stderr"] or "git for-each-ref failed")
    merged = runner(["git", "branch", "--merged", main_ref, "--format=%(refname:short)"],
                    timeout=60)
    merged_names = set(merged["stdout"].splitlines()) if merged["returncode"] == 0 else set()
    now_ts = now or time.time()
    rows = []
    for line in refs["stdout"].splitlines():
        name, sha, timestamp, track = (line.split("|", 3) + ["", "", "", ""])[:4]
        try:
            age_days = max(0, int((now_ts - float(timestamp)) / 86400))
        except ValueError:
            age_days = None
        status = []
        if name in merged_names:
            status.append("merged")
        if "gone" in track:
            status.append("upstream-gone")
        if age_days is not None and age_days >= stale_days:
            status.append("stale")
        if not status:
            status.append("active")
        rows.append({"branch": name, "head": sha, "age_days": age_days,
                     "upstream": track, "status": status})
    return sorted(rows, key=lambda row: (-(row["age_days"] or 0), row["branch"]))


def inventory(root=common.ROOT, stale_days=90, lock_stale_minutes=15, jobs=8):
    worktrees = worktree_rows(root, jobs=jobs)
    resources = docker_resources()
    slots = dev_slot.SlotManager().status()
    sandboxes = sandbox_rows(worktrees, resources)
    return {
        "schema": "bakata.dev.inventory.v1",
        "generated_at": common.utc_now(),
        "root": str(root),
        "worktrees": worktrees,
        "branches": branch_rows(stale_days=stale_days),
        "sandboxes": sandboxes,
        "docker_plan": docker_plan(sandboxes),
        "git_locks": git_lock_rows(worktrees, lock_stale_minutes),
        "docker_space": docker_space(),
        "slots": slots,
        "cache": dev_cache.stats(),
    }


def render(payload):
    lines = ["Bakatá worktree/branch/space inventory", ""]
    dirty = [row for row in payload["worktrees"] if row["dirty"]]
    lines.append(f"Worktrees: {len(payload['worktrees'])} "
                 f"({len(dirty)} with pending changes, "
                 f"{sum(1 for row in payload['worktrees'] if row['prunable'])} prunable)")
    for row in payload["worktrees"]:
        flags = []
        if row["dirty"]:
            flags.append(f"{row['dirty']} dirty")
        if row["locked"]:
            flags.append("locked")
        if row["prunable"]:
            flags.append("prunable")
        if row["sandboxes"]:
            flags.append("sandboxes=" + ",".join(row["sandboxes"]))
        lines.append(f"  {row['instance']}  {row['branch']:<42} "
                     f"{'; '.join(flags) or 'clean':<38} {row['path']}")
    branches = payload["branches"]
    counts = {}
    for row in branches:
        for status in row["status"]:
            counts[status] = counts.get(status, 0) + 1
    lines += ["", f"Branches: {len(branches)} local · " + ", ".join(
        f"{key}={value}" for key, value in sorted(counts.items()))]
    for row in branches[:12]:
        lines.append(f"  {row['age_days'] if row['age_days'] is not None else '?':>4}d "
                     f"{row['branch']:<46} {','.join(row['status'])}")
    sandboxes = payload["sandboxes"]
    lines += ["", f"Sandboxes: {len(sandboxes)}"]
    for row in sandboxes:
        state = "orphaned" if row["orphaned"] else ("running" if row["running"] else "stopped")
        lines.append(f"  {row['project']:<34} {state:<9} containers={row['containers']} "
                     f"volumes={row['volumes']}")
    planned = [row for row in payload.get("docker_plan", []) if row["action"]]
    if planned:
        lines += ["", "Docker sandbox plan (dry-run; nothing is executed):"]
        for row in planned:
            lines.append(f"  {row['project']}: {row['action']}")
        lines.append("  shared images/build cache are left untouched (other agents use them)")
    locks = payload["git_locks"]
    stale_locks = [row for row in locks if row["stale"]]
    stale_slots = [lease for lease in payload["slots"]["leases"] if lease["stale"]]
    lines += ["", f"Session recovery: {len(stale_locks)} stale git lock(s), "
                  f"{len(stale_slots)} stale slot lease(s)"]
    for row in stale_locks:
        lines.append(f"  {row['age_minutes']:>6.1f} min  {row['path']}")
    if stale_slots:
        lines.append("  run: python scripts/dev_slot.py prune")
    space = payload["docker_space"]
    if space:
        lines += ["", "Docker space (read-only):"]
        for kind, row in sorted(space.items()):
            lines.append(f"  {kind:<14} {row['size']:>10}  reclaimable {row['reclaimable']}")
    cache = payload["cache"]["total"]
    lines += ["", f"Bakatá cache: {common.human_bytes(cache['bytes'])} "
                  f"({cache['files']} files) at {cache['path']}"]
    lines.append("Cleanup is dry-run by default: "
                 "python scripts/dev_inventory.py --clean-cache --days 30")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--stale-days", type=int, default=90)
    parser.add_argument("--lock-stale-minutes", type=float, default=15)
    parser.add_argument("--jobs", type=int, default=8, help="parallel read-only git status checks")
    parser.add_argument("--clean-cache", action="store_true",
                        help="plan (or apply with --apply) pruning of old cache files")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--apply", action="store_true", help="actually delete planned cache files")
    parser.add_argument("--yes", action="store_true", help="confirm --apply / --docker-apply")
    parser.add_argument("--docker-apply", action="append", default=[], metavar="PROJECT",
                        help="tear down exactly this sandbox Compose project (dry-run without --yes)")
    parser.add_argument("--allow-owned", action="store_true",
                        help="permit --docker-apply on a project owned by an existing worktree")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    try:
        if args.docker_apply:
            payload = inventory(stale_days=args.stale_days,
                                lock_stale_minutes=args.lock_stale_minutes,
                                jobs=args.jobs)
            targets, refused = cleanup_targets(
                payload["sandboxes"], args.docker_apply, args.allow_owned)
            for row in targets:
                command = f"docker compose -p {row['project']} down --volumes"
                if not args.yes:
                    print(f"Would run: {command}")
                    continue
                result = docker_cleanup(row["project"])
                print(f"[{'ok' if result['returncode'] == 0 else 'FAIL'}] {command}")
                if result["stdout"]:
                    print(result["stdout"])
                if result["stderr"]:
                    print(result["stderr"], file=sys.stderr)
                if result["returncode"] != 0:
                    return result["returncode"]
            for row in refused:
                print(f"refused {row['project']}: {row['reason']}", file=sys.stderr)
            if refused and not targets:
                return 2
            return 0
        if args.clean_cache:
            if args.apply and not args.yes:
                print("refusing to delete cache files without --yes", file=sys.stderr)
                return 2
            planned = dev_cache.prune(days=args.days, dry_run=not args.apply)
            action = "Removed" if args.apply else "Would remove"
            print(f"{action} {len(planned)} cache file(s) older than {args.days} day(s) "
                  f"under {common.cache_root()}")
            if not args.apply:
                print("Add --apply --yes to delete them; branches and worktrees are never touched.")
            return 0
        payload = inventory(stale_days=args.stale_days,
                            lock_stale_minutes=args.lock_stale_minutes,
                            jobs=args.jobs)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"inventory failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(payload, indent=2, sort_keys=True) if args.json else render(payload))
    return 0


if __name__ == "__main__":
    sys.exit(main())

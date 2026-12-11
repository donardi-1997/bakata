#!/usr/bin/env python3
"""Coordination workspace on top of the Bakatá Agent Bus.

Adds shared tasks with dependencies, cooperative resource claims with TTL and
safe recovery, persistent checkpoints and one aggregate view for Control.
It reuses BAB storage, locking and identity rules; it is not a parallel bus.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid

import bab

TASKS_SCHEMA = "bakata-agent-bus-tasks-v1"
CLAIMS_SCHEMA = "bakata-agent-bus-claims-v1"
WORKSPACE_SCHEMA = "bakata-agent-bus-workspace-v1"
TASK_STATUSES = ("open", "in-progress", "blocked", "done")
TASK_PRIORITIES = ("low", "normal", "high", "urgent")
PRIORITY_ORDER = {value: index for index, value in enumerate(TASK_PRIORITIES)}
CLAIM_TTL = 3600
MIN_TTL = 60
MAX_TTL = 86400
RESOURCE = re.compile(r"(file|component|port|container|sandbox):[^\s]{1,200}")


def tasks_path(root):
    return Path(root) / "tasks.json"


def claims_path(root):
    return Path(root) / "claims.json"


def checkpoints_path(root, agent):
    return bab.agent_dir(root, agent) / "checkpoints.jsonl"


def _load(path, schema, key):
    path = Path(path)
    if not path.exists():
        return {"schema": schema, key: {}}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(payload, dict) or payload.get("schema") != schema
            or not isinstance(payload.get(key), dict)):
        raise ValueError(f"invalid coordination file: {path}")
    return payload


def load_tasks(root):
    return _load(tasks_path(root), TASKS_SCHEMA, "tasks")


def load_claims(root):
    return _load(claims_path(root), CLAIMS_SCHEMA, "claims")


def _save(path, payload):
    bab.write_json_atomic(Path(path), payload)


def _task_graph(tasks):
    return {task_id: set(task.get("depends_on") or []) for task_id, task in tasks.items()}


def _check_dependencies(tasks, dependencies):
    missing = sorted(set(dependencies) - set(tasks))
    if missing:
        raise ValueError("unknown task dependency: " + ", ".join(missing))
    return sorted(set(dependencies))


def _check_cycle(tasks, extra=None):
    graph = _task_graph(tasks)
    for task_id, dependencies in (extra or {}).items():
        graph.setdefault(task_id, set()).update(dependencies)
    cycles = bab.find_cycles(graph)
    if cycles:
        raise ValueError("dependency cycle: " + " -> ".join(cycles[0]))


def add_task(root, title, owner, priority="normal", depends_on=None, component="",
             description=""):
    bab.validate_agent(owner, root)
    title = (title or "").strip()
    if not 1 <= len(title) <= 200:
        raise ValueError("task title must be 1..200 characters")
    if priority not in TASK_PRIORITIES:
        raise ValueError("unsupported task priority")
    with bab.file_lock(Path(root) / ".tasks.lock"):
        payload = load_tasks(root)
        dependencies = _check_dependencies(payload["tasks"], depends_on or [])
        identifier = "task-" + uuid.uuid4().hex[:12]
        _check_cycle(payload["tasks"], {identifier: dependencies})
        task = {
            "id": identifier,
            "title": title,
            "owner": owner,
            "priority": priority,
            "status": "open",
            "depends_on": dependencies,
            "component": component[:200],
            "description": description[:2000],
            "checkpoint": "",
            "created_at": bab.utc_now(),
            "updated_at": bab.utc_now(),
        }
        payload["tasks"][identifier] = task
        _save(tasks_path(root), payload)
    return task


def update_task(root, task_id, status=None, owner=None, priority=None,
                add_dependency=None, checkpoint=None):
    with bab.file_lock(Path(root) / ".tasks.lock"):
        payload = load_tasks(root)
        task = payload["tasks"].get(task_id)
        if task is None:
            raise ValueError(f"unknown task: {task_id}")
        if status is not None:
            if status not in TASK_STATUSES:
                raise ValueError("unsupported task status")
            task["status"] = status
        if owner is not None:
            bab.validate_agent(owner, root)
            task["owner"] = owner
        if priority is not None:
            if priority not in TASK_PRIORITIES:
                raise ValueError("unsupported task priority")
            task["priority"] = priority
        if add_dependency:
            dependencies = _check_dependencies(payload["tasks"], add_dependency)
            merged = sorted(set(task["depends_on"]) | set(dependencies))
            _check_cycle(payload["tasks"], {task_id: merged})
            task["depends_on"] = merged
        if checkpoint is not None:
            task["checkpoint"] = checkpoint[:500]
        task["updated_at"] = bab.utc_now()
        _save(tasks_path(root), payload)
    return task


def task_view(task, tasks):
    dependencies = [
        {"id": dependency, "title": tasks[dependency]["title"],
         "status": tasks[dependency]["status"], "owner": tasks[dependency]["owner"]}
        for dependency in task["depends_on"] if dependency in tasks
    ]
    blocked_by = [item["id"] for item in dependencies if item["status"] != "done"]
    return {
        **task,
        "dependencies": dependencies,
        "blocked_by": blocked_by,
        "ready": task["status"] != "done" and not blocked_by,
    }


def list_tasks(root, owner=None, status=None):
    payload = load_tasks(root)
    rows = [task_view(task, payload["tasks"]) for task in payload["tasks"].values()]
    if owner:
        rows = [row for row in rows if row["owner"] == owner]
    if status:
        rows = [row for row in rows if row["status"] == status]
    return sorted(rows, key=lambda row: (
        row["status"] == "done", PRIORITY_ORDER.get(row["priority"], 9), row["created_at"]))


def normalize_resource(resource):
    if not isinstance(resource, str) or not RESOURCE.fullmatch(resource):
        raise ValueError("resource must look like file:path, component:name, port:8080, "
                         "container:name or sandbox:<instance>-<env>")
    kind, value = resource.split(":", 1)
    value = value.strip()
    if kind == "file":
        value = value.replace("\\", "/").lstrip("./").rstrip("/")
    if kind == "port":
        if not value.isdigit() or not 1 <= int(value) <= 65535:
            raise ValueError("port resource must be 1..65535")
        value = str(int(value))
    if not value:
        raise ValueError("resource value must not be empty")
    return f"{kind}:{value}"


def resources_overlap(first, second):
    if first == second:
        return True
    kind_a, value_a = first.split(":", 1)
    kind_b, value_b = second.split(":", 1)
    if kind_a == kind_b == "file":
        return value_a.startswith(value_b + "/") or value_b.startswith(value_a + "/")
    return False


def claim_resource(root, resource, agent, task=None, ttl=CLAIM_TTL, note="",
                   force=False, now=None):
    bab.validate_agent(agent, root)
    resource = normalize_resource(resource)
    if not MIN_TTL <= int(ttl) <= MAX_TTL:
        raise ValueError(f"ttl must be {MIN_TTL}..{MAX_TTL} seconds")
    if task is not None and task not in load_tasks(root)["tasks"]:
        raise ValueError(f"unknown task: {task}")
    now = time.time() if now is None else now
    with bab.file_lock(Path(root) / ".claims.lock"):
        payload = load_claims(root)
        claims = payload["claims"]
        conflicts = []
        for existing, record in claims.items():
            if float(record.get("expires_at") or 0) <= now:
                continue
            if existing == resource:
                if record.get("agent") != agent:
                    conflicts.append(existing)
            elif resources_overlap(existing, resource):
                conflicts.append(existing)
        if conflicts and not force:
            record = claims[conflicts[0]]
            raise ValueError(
                f"resource already claimed: {conflicts[0]} by {record.get('agent')} "
                f"until {int(float(record.get('expires_at') or 0))}")
        record = {
            "resource": resource,
            "agent": agent,
            "task": task,
            "note": (note or "")[:200],
            "claimed_at": bab.utc_now(),
            "expires_at": now + int(ttl),
            "token": uuid.uuid4().hex,
        }
        claims[resource] = record
        _save(claims_path(root), payload)
    return record


def release_resource(root, resource, agent):
    bab.validate_agent(agent, root)
    resource = normalize_resource(resource)
    with bab.file_lock(Path(root) / ".claims.lock"):
        payload = load_claims(root)
        record = payload["claims"].get(resource)
        if record is None:
            raise ValueError(f"resource is not claimed: {resource}")
        if record.get("agent") != agent:
            raise ValueError(f"resource is owned by {record.get('agent')}, not {agent}")
        del payload["claims"][resource]
        _save(claims_path(root), payload)
    return {"resource": resource, "released": True, "agent": agent}


def claims_view(root, include_expired=False, now=None):
    now = time.time() if now is None else now
    rows = []
    for resource, record in load_claims(root)["claims"].items():
        expired = float(record.get("expires_at") or 0) <= now
        if expired and not include_expired:
            continue
        rows.append({**record, "expired": expired})
    return sorted(rows, key=lambda row: row["resource"])


def record_checkpoint(root, agent, note, task=""):
    bab.validate_agent(agent, root)
    note = (note or "").strip()
    if not 1 <= len(note) <= 2000:
        raise ValueError("checkpoint note must be 1..2000 characters")
    bab.assert_no_secrets(note)
    row = {"agent": agent, "task": task, "note": note, "timestamp": bab.utc_now()}
    path = checkpoints_path(root, agent)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(descriptor, (json.dumps(row, sort_keys=True) + "\n").encode("utf-8"))
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    bab.update_state(root, agent, checkpoint=note[:500], task=task or None)
    return row


def default_supervisor_root():
    override = os.environ.get("BAKATA_SUPERVISOR_DIR")
    if override:
        return Path(override)
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "Bakata" / "supervisor"
    base = os.environ.get("XDG_RUNTIME_DIR") or str(Path.home() / ".cache")
    return Path(base) / "bakata-supervisor"


def load_session_registry(supervisor_root=None):
    path = Path(supervisor_root or default_supervisor_root()) / "registry.json"
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    sessions = payload.get("sessions") if isinstance(payload, dict) else None
    if not isinstance(sessions, dict):
        raise ValueError(f"invalid supervisor registry: {path}")
    return {record["agent"]: record for record in sessions.values()
            if isinstance(record, dict) and isinstance(record.get("agent"), str)}


def _read_env(path):
    values = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("'\"")
    return values


def sandbox_inventory(sandbox_root=None):
    root = Path(sandbox_root) if sandbox_root else Path(
        os.environ.get("BAKATA_SANDBOX_DIR", Path(bab.__file__).resolve().parents[1] / ".sandbox"))
    rows = []
    if root.is_dir():
        for directory in sorted(root.iterdir()):
            env_file = directory / ".env"
            if not directory.is_dir() or not env_file.exists():
                continue
            values = _read_env(env_file)
            ports = {key: int(values[key]) for key in
                     ("WP_PORT", "MAILPIT_HTTP_PORT", "MAILPIT_SMTP_PORT")
                     if values.get(key, "").isdigit()}
            rows.append({
                "name": directory.name,
                "project": values.get("COMPOSE_PROJECT_NAME"),
                "url": values.get("WP_URL"),
                "ports": ports,
            })
    return rows


def workspace(root, supervisor_root=None, sandbox_root=None, active_sessions=None):
    root = Path(root)
    sessions = load_session_registry(supervisor_root)
    active = active_sessions if isinstance(active_sessions, dict) else {}
    tasks = list_tasks(root)
    claims = claims_view(root, include_expired=True)
    sandboxes = sandbox_inventory(sandbox_root)
    resolved = bab.response_references(root)
    agents = []
    for agent in bab.load_agents(root):
        state = bab.read_state(root, agent)
        unread, invalid = bab.read_inbox(root, agent)
        pending_triage = bab.triage_summary(bab.triage(unread, resolved))
        session = sessions.get(agent, {})
        session_id = session.get("session_id")
        active_value = "unknown"
        session_entry = active.get(agent)
        if (session_id and isinstance(session_entry, dict)
                and session_entry.get("session_id") == session_id
                and isinstance(session_entry.get("active"), bool)):
            active_value = session_entry["active"]
        agents.append({
            "id": agent,
            "registered": bool(state["worktree"] or state["responsibility"]),
            "worktree": state["worktree"] or None,
            "responsibility": state["responsibility"] or None,
            "goal": state["goal"] or None,
            "task": state["task"] or None,
            "blockers": state["blockers"],
            "checkpoint": state["checkpoint"] or None,
            "last_activity": state["last_activity"],
            "pending_messages": len(unread),
            "pending_triage": pending_triage,
            "invalid_messages": len(invalid),
            "session_id": session_id,
            "session_consent": bool(session.get("consent")),
            "session_active": active_value,
            "open_tasks": len([row for row in tasks
                                if row["owner"] == agent and row["status"] != "done"]),
            "claims": [row["resource"] for row in claims if row["agent"] == agent and not row["expired"]],
        })
    ready = [row for row in tasks if row["ready"]]
    by_status = {status: len([row for row in tasks if row["status"] == status])
                 for status in TASK_STATUSES}
    candidates = []
    for row in agents:
        owned_ready = [task for task in ready if task["owner"] == row["id"]]
        action_count = row["pending_triage"]["action"]
        if not action_count and not owned_ready:
            continue
        if row["session_active"] is True:
            reason = "session busy"
        elif row["session_active"] == "unknown":
            reason = "pending work; session state unknown"
        else:
            reason = "pending work; session idle"
        candidates.append({
            "agent": row["id"],
            "session_id": row["session_id"],
            "pending_messages": row["pending_messages"],
            "pending_action": action_count,
            "ready_tasks": len(owned_ready),
            "session_active": row["session_active"],
            "reason": reason,
        })
    return {
        "schema": WORKSPACE_SCHEMA,
        "generated_at": bab.utc_now(),
        "root": str(root),
        "agents": agents,
        "tasks": {
            "total": len(tasks),
            "ready": len(ready),
            "by_status": by_status,
            "items": tasks,
        },
        "claims": {
            "active": len([row for row in claims if not row["expired"]]),
            "expired": len([row for row in claims if row["expired"]]),
            "items": claims,
        },
        "sandboxes": sandboxes,
        "reactivation_candidates": candidates,
        "control": {
            "agents": len(agents),
            "registered": len([row for row in agents if row["registered"]]),
            "pending_messages": sum(row["pending_messages"] for row in agents),
            "pending_action": sum(row["pending_triage"]["action"] for row in agents),
            "pending_resolved": sum(row["pending_triage"]["resolved"] for row in agents),
            "pending_informational": sum(
                row["pending_triage"]["informational"] for row in agents),
            "tasks": len(tasks),
            "ready_tasks": len(ready),
            "claims": len([row for row in claims if not row["expired"]]),
            "blockers": sum(len(row["blockers"]) for row in agents),
            "sessions_mapped": len([row for row in agents if row["session_id"]]),
        },
    }


def _print_tasks(rows, as_json):
    if as_json:
        print(json.dumps({"tasks": rows}, indent=2, sort_keys=True, ensure_ascii=False))
        return
    for row in rows:
        flag = "READY" if row["ready"] else ("DONE" if row["status"] == "done" else "WAIT")
        print(f"{row['id']:<18} {row['priority']:<6} {row['status']:<11} {flag:<5} "
              f"{row['owner']:<3} {row['title']}")
        if row["blocked_by"]:
            print(f"    blocked by: {', '.join(row['blocked_by'])}")


def _print_workspace(payload):
    print(f"Workspace {payload['generated_at']} · agents "
          f"{payload['control']['registered']}/{payload['control']['agents']} registered · "
          f"tasks {payload['control']['tasks']} ({payload['control']['ready_tasks']} ready) · "
          f"claims {payload['control']['claims']}")
    print(f"\n{'agent':<5} {'reg':>3} {'unread':>6} {'tasks':>5} {'claims':>6} "
          f"{'session':<30} worktree")
    for row in payload["agents"]:
        print(f"{row['id']:<5} {('yes' if row['registered'] else 'no'):>3} "
              f"{row['pending_messages']:>6} {row['open_tasks']:>5} {len(row['claims']):>6} "
              f"{(row['session_id'] or '-'):<30} {row['worktree'] or '-'}")
    if payload["tasks"]["items"]:
        print("\nTasks:")
        _print_tasks(payload["tasks"]["items"], False)
    if payload["reactivation_candidates"]:
        print("\nReactivation candidates:")
        for row in payload["reactivation_candidates"]:
            print(f"  {row['agent']} session={row['session_id'] or '-'} "
                  f"pending={row['pending_messages']} ready={row['ready_tasks']} "
                  f"active={row['session_active']} :: {row['reason']}")


def main(argv=None, root=None):
    parser = argparse.ArgumentParser(prog="bab workspace", description=__doc__)
    parser.add_argument("--root", type=Path, help="BAB root")
    subparsers = parser.add_subparsers(dest="command", required=True)

    task_parser = subparsers.add_parser("task", help="shared task registry")
    task_sub = task_parser.add_subparsers(dest="task_command", required=True)
    task_add = task_sub.add_parser("add")
    task_add.add_argument("--title", required=True)
    task_add.add_argument("--owner", required=True)
    task_add.add_argument("--priority", choices=TASK_PRIORITIES, default="normal")
    task_add.add_argument("--depends-on", action="append", default=[])
    task_add.add_argument("--component", default="")
    task_add.add_argument("--description", default="")
    task_add.add_argument("--json", action="store_true")
    task_list = task_sub.add_parser("list")
    task_list.add_argument("--owner")
    task_list.add_argument("--status", choices=TASK_STATUSES)
    task_list.add_argument("--json", action="store_true")
    task_update = task_sub.add_parser("update")
    task_update.add_argument("task_id")
    task_update.add_argument("--status", choices=TASK_STATUSES)
    task_update.add_argument("--owner")
    task_update.add_argument("--priority", choices=TASK_PRIORITIES)
    task_update.add_argument("--add-dependency", action="append", default=[])
    task_update.add_argument("--checkpoint")
    task_update.add_argument("--json", action="store_true")
    task_done = task_sub.add_parser("done")
    task_done.add_argument("task_id")
    task_done.add_argument("--json", action="store_true")

    claim_parser = subparsers.add_parser("claim", help="claim a file/component/port/container/sandbox")
    claim_parser.add_argument("resource")
    claim_parser.add_argument("--agent", required=True)
    claim_parser.add_argument("--task")
    claim_parser.add_argument("--ttl", type=int, default=CLAIM_TTL)
    claim_parser.add_argument("--note", default="")
    claim_parser.add_argument("--force", action="store_true")
    release_parser = subparsers.add_parser("release", help="release your claim")
    release_parser.add_argument("resource")
    release_parser.add_argument("--agent", required=True)
    claims_parser = subparsers.add_parser("claims", help="list cooperative claims")
    claims_parser.add_argument("--all", action="store_true", help="include expired claims")
    claims_parser.add_argument("--json", action="store_true")
    checkpoint_parser = subparsers.add_parser("checkpoint", help="persist a checkpoint")
    checkpoint_parser.add_argument("--agent", required=True)
    checkpoint_parser.add_argument("--note", required=True)
    checkpoint_parser.add_argument("--task", default="")
    checkpoint_parser.add_argument("--json", action="store_true")
    board_parser = subparsers.add_parser("board", help="central workspace view")
    board_parser.add_argument("--json", action="store_true")
    board_parser.add_argument("--supervisor-root", type=Path)
    board_parser.add_argument("--sandbox-root", type=Path)
    board_parser.add_argument("--active-sessions", type=Path)

    args = parser.parse_args(argv)
    root = Path(root) if root is not None else bab.resolve_root(args.root)
    try:
        if args.command == "task":
            if args.task_command == "add":
                task = add_task(root, args.title, args.owner, args.priority,
                                args.depends_on, args.component, args.description)
                print(json.dumps(task, indent=2, sort_keys=True) if args.json
                      else f"{task['id']} {task['priority']} {task['owner']} {task['title']}")
            elif args.task_command == "list":
                _print_tasks(list_tasks(root, args.owner, args.status), args.json)
            elif args.task_command == "update":
                task = update_task(root, args.task_id, args.status, args.owner,
                                   args.priority, args.add_dependency, args.checkpoint)
                print(json.dumps(task, indent=2, sort_keys=True) if args.json
                      else f"updated {task['id']} status={task['status']}")
            else:
                task = update_task(root, args.task_id, status="done")
                print(json.dumps(task, indent=2, sort_keys=True) if args.json
                      else f"done {task['id']}")
            return 0
        if args.command == "claim":
            record = claim_resource(root, args.resource, args.agent, args.task,
                                    args.ttl, args.note, args.force)
            print(json.dumps(record, indent=2, sort_keys=True))
            return 0
        if args.command == "release":
            print(json.dumps(release_resource(root, args.resource, args.agent), indent=2))
            return 0
        if args.command == "claims":
            rows = claims_view(root, include_expired=args.all)
            if args.json:
                print(json.dumps({"claims": rows}, indent=2, sort_keys=True))
            else:
                for row in rows:
                    print(f"{row['resource']:<48} {row['agent']:<3} "
                          f"{'expired' if row['expired'] else 'active':<8} "
                          f"expires={int(float(row['expires_at']))} task={row['task'] or '-'}")
                if not rows:
                    print("(no claims)")
            return 0
        if args.command == "checkpoint":
            row = record_checkpoint(root, args.agent, args.note, args.task)
            print(json.dumps(row, indent=2, sort_keys=True) if args.json
                  else f"checkpoint {row['agent']} {row['timestamp']} {row['note'][:80]}")
            return 0
        if args.command == "board":
            active = None
            if args.active_sessions:
                active = json.loads(args.active_sessions.read_text(encoding="utf-8"))
            payload = workspace(root, args.supervisor_root, args.sandbox_root, active)
            if args.json:
                print(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False))
            else:
                _print_workspace(payload)
            return 0
    except TimeoutError as exc:
        print(f"workspace lock timeout: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"workspace failed: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())

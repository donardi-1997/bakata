#!/usr/bin/env python3
"""Bakatá Agent Bus (BAB): local asynchronous mailboxes for the five agents.

The bus lives outside git worktrees (default ``$HOME/Documents/Bakata-Agent-Bus``
or ``BAKATA_AGENT_BUS``), stores immutable versioned JSON messages, and uses
atomic publishes plus OS file locks. It is a coordination channel only: it
never authorizes production changes and must not carry secrets or PII.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone

AGENTS = ("A1", "A2", "A3", "A4", "A5")
DEFAULT_AGENTS = AGENTS
AGENT_ID = re.compile(r"A[0-9]{1,2}")
AGENTS_SCHEMA = "bakata-agent-bus-agents-v1"
MAX_AGENTS = 32
TYPES = ("request", "response", "ack", "blocker", "handoff", "broadcast")
PRIORITIES = ("low", "normal", "high", "urgent")
ACTIONABLE_TYPES = frozenset({"request", "blocker", "handoff"})
INFORMATIONAL_TYPES = frozenset({"ack", "broadcast"})
CATEGORY_ORDER = {"action": 0, "resolved": 1, "informational": 2}
PRIORITY_ORDER = {"urgent": 0, "high": 1, "normal": 2, "low": 3}
MESSAGE_SCHEMA = "bakata-agent-bus-message-v1"
STATE_SCHEMA = "bakata-agent-bus-state-v1"
ACKS_SCHEMA = "bakata-agent-bus-acks-v1"
PROTOCOL_SCHEMA = "bakata-agent-bus-protocol-v1"
ROOT_ENV = "BAKATA_AGENT_BUS"
MAX_SUBJECT = 200
MAX_CONTENT = 20000
MAX_REFERENCES = 32
STALE_TEMP_SECONDS = 3600
STALE_STATE_SECONDS = 86400
MESSAGE_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")

SECRET_PATTERNS = (
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key|credential)\b['\"]?\s*[:=]\s*\S+"),
)


class BabError(RuntimeError):
    pass


class MessageNotFound(BabError):
    pass


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_timestamp(value):
    if not isinstance(value, str) or not TIMESTAMP.fullmatch(value):
        raise ValueError("timestamp must be UTC ISO-8601 like 2026-12-10T00:00:00Z")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def wsl_path_from_windows(value):
    """Map C:\\Users\\x to /mnt/c/Users/x for WSL interop."""
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"([A-Za-z]):[\\/](.*)", value.strip())
    if not match:
        return None
    return "/mnt/" + match.group(1).lower() + "/" + match.group(2).replace("\\", "/").rstrip("/")


def is_wsl():
    try:
        return "microsoft" in Path("/proc/version").read_text(encoding="utf-8").lower()
    except OSError:
        return False


def _windows_home_from_wsl():
    try:
        result = subprocess.run(
            ["cmd.exe", "/c", "echo", "%USERPROFILE%"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = (result.stdout or "").strip()
    if not value or "%USERPROFILE%" in value:
        return None
    return value


def default_root():
    override = os.environ.get(ROOT_ENV)
    if override:
        return Path(override)
    if is_wsl():
        windows_home = _windows_home_from_wsl()
        mapped = wsl_path_from_windows(windows_home) if windows_home else None
        if mapped:
            return Path(mapped) / "Documents" / "Bakata-Agent-Bus"
    return Path.home() / "Documents" / "Bakata-Agent-Bus"


def resolve_root(value):
    return Path(value) if value else default_root()


def git_worktree_containing(path):
    current = Path(path).resolve()
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def validate_root(root, allow_worktree=False):
    root = Path(root)
    conflict = git_worktree_containing(root)
    if conflict and not allow_worktree:
        raise ValueError(
            f"bus root must be independent of git worktrees (found {conflict}); "
            "use --allow-worktree to override")
    return root


def validate_agent(agent, root=None):
    if not isinstance(agent, str) or not AGENT_ID.fullmatch(agent):
        raise ValueError("agent must match A<number> (for example A1 or A6)")
    if root is not None and agent not in load_agents(root):
        raise ValueError(
            f"agent {agent} is not in the authorized registry at {agents_path(root)}")
    return agent


def agents_dir(root):
    return Path(root) / "agents"


def agent_dir(root, agent):
    return agents_dir(root) / validate_agent(agent, root)


def inbox_dir(root, agent):
    return agent_dir(root, agent) / "inbox"


def broadcast_dir(root):
    return Path(root) / "broadcasts"


def state_path(root, agent):
    return agent_dir(root, agent) / "state.json"


def acks_path(root, agent):
    return agent_dir(root, agent) / "acks.json"


def agents_path(root):
    return Path(root) / "agents.json"


def load_agents(root):
    """Authorized identities; a legacy bus without agents.json keeps A1-A5."""
    path = agents_path(root)
    if not path.exists():
        return DEFAULT_AGENTS
    payload = json.loads(path.read_text(encoding="utf-8"))
    values = payload.get("agents") if isinstance(payload, dict) else None
    if (not isinstance(payload, dict) or payload.get("schema") != AGENTS_SCHEMA
            or not isinstance(values, list) or not values or len(values) > MAX_AGENTS
            or any(not isinstance(value, str) or not AGENT_ID.fullmatch(value)
                   for value in values)
            or len(set(values)) != len(values)):
        raise ValueError(f"invalid agent registry: {path}")
    return tuple(values)


def agent_names(root):
    path = agents_path(root)
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    names = payload.get("names") if isinstance(payload, dict) else None
    if not isinstance(names, dict):
        return {}
    registered = load_agents(root)
    return {key: value for key, value in names.items()
            if key in registered and isinstance(value, str)}


def _write_agents(root, values, names):
    write_json_atomic(agents_path(root), {
        "schema": AGENTS_SCHEMA,
        "agents": list(values),
        "names": dict(names),
        "updated_at": utc_now(),
    })


def add_agent(root, agent, name=""):
    """Authorize one identity without touching any other mailbox or state."""
    validate_agent(agent)
    with file_lock(Path(root) / ".agents.lock"):
        values = list(load_agents(root))
        names = agent_names(root)
        if agent in values:
            return {"agent": agent, "added": False, "agents": values}
        if len(values) >= MAX_AGENTS:
            raise ValueError(f"agent registry limit reached ({MAX_AGENTS})")
        values.append(agent)
        if name:
            names[agent] = name
        _write_agents(root, values, names)
    inbox_dir(root, agent).mkdir(parents=True, exist_ok=True)
    if not state_path(root, agent).exists():
        write_json_atomic(state_path(root, agent), default_state(agent))
    return {"agent": agent, "added": True, "agents": values}


def remove_agent(root, agent):
    """Remove an identity only when it has no mailbox, ACK or state history."""
    validate_agent(agent, root)
    with file_lock(Path(root) / ".agents.lock"):
        inbox = inbox_dir(root, agent)
        messages = list(inbox.glob("*.json")) if inbox.is_dir() else []
        ledger = read_acks(root, agent)["acks"]
        state = read_state(root, agent)
        if messages or ledger or state["goal"] or state["task"] or state["worktree"]:
            raise ValueError(
                f"refusing to remove {agent}: mailbox, ACKs or state contain history")
        values = [value for value in load_agents(root) if value != agent]
        if len(values) == len(load_agents(root)):
            raise ValueError(f"{agent} is not registered")
        names = agent_names(root)
        names.pop(agent, None)
        _write_agents(root, values, names)
    return {"agent": agent, "removed": True, "agents": values}


def assert_no_secrets(text):
    text = str(text or "")
    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            raise ValueError(
                "refusing to store secret-like content; the Agent Bus is not a "
                "credential store (remove passwords, tokens or private keys)")


def validate_message(payload):
    if not isinstance(payload, dict):
        raise ValueError("message must be a JSON object")
    required = {"schema", "id", "type", "sender", "recipient", "timestamp", "priority",
                "subject", "content", "references", "correlation_id"}
    missing = required - set(payload)
    extra = set(payload) - required
    if missing or extra:
        raise ValueError(f"message fields mismatch: missing={sorted(missing)} "
                         f"extra={sorted(extra)}")
    if payload["schema"] != MESSAGE_SCHEMA:
        raise ValueError("unsupported message schema")
    if not isinstance(payload["id"], str) or not MESSAGE_ID.fullmatch(payload["id"]):
        raise ValueError("message id must be a UUID")
    if payload["type"] not in TYPES:
        raise ValueError("unsupported message type")
    validate_agent(payload["sender"])
    if payload["type"] == "broadcast":
        if payload["recipient"] != "*":
            raise ValueError("broadcast recipient must be *")
    else:
        validate_agent(payload["recipient"])
        if payload["recipient"] == payload["sender"]:
            raise ValueError("sender and recipient must differ")
    parse_timestamp(payload["timestamp"])
    if payload["priority"] not in PRIORITIES:
        raise ValueError("unsupported priority")
    subject = payload["subject"]
    if not isinstance(subject, str) or not 1 <= len(subject.strip()) <= MAX_SUBJECT:
        raise ValueError(f"subject must be 1..{MAX_SUBJECT} characters")
    content = payload["content"]
    if not isinstance(content, str) or not 1 <= len(content) <= MAX_CONTENT:
        raise ValueError(f"content must be 1..{MAX_CONTENT} characters")
    references = payload["references"]
    if (not isinstance(references, list) or len(references) > MAX_REFERENCES
            or any(not isinstance(item, str) or not 1 <= len(item) <= 128 for item in references)):
        raise ValueError("references must be a bounded list of short strings")
    correlation = payload["correlation_id"]
    if not isinstance(correlation, str) or not 1 <= len(correlation) <= 128:
        raise ValueError("correlation_id must be 1..128 characters")
    assert_no_secrets("\n".join([subject, content, *references, correlation]))
    return payload


def default_state(agent):
    return {
        "schema": STATE_SCHEMA,
        "agent": validate_agent(agent),
        "goal": "",
        "task": "",
        "blockers": [],
        "checkpoint": "",
        "worktree": "",
        "responsibility": "",
        "last_activity": None,
        "updated_at": None,
    }


def validate_state(payload):
    if not isinstance(payload, dict) or payload.get("schema") != STATE_SCHEMA:
        raise ValueError("invalid agent state schema")
    validate_agent(payload.get("agent"))
    for key in ("goal", "task", "checkpoint", "worktree", "responsibility"):
        if not isinstance(payload.get(key), str):
            raise ValueError(f"state {key} must be a string")
    blockers = payload.get("blockers")
    if not isinstance(blockers, list) or any(not isinstance(item, str) for item in blockers):
        raise ValueError("state blockers must be a list of strings")
    assert_no_secrets("\n".join([payload["goal"], payload["task"], payload["checkpoint"],
                                 *blockers, payload["responsibility"]]))
    return payload


def _message_bytes(payload):
    return (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def _write_temp(directory, payload):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    temp = directory / (".tmp-" + uuid.uuid4().hex)
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(_message_bytes(payload))
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        with contextlib.suppress(OSError):
            temp.unlink()
        raise
    return temp


def _publish_json_posix(target, payload):
    """Publish relative to pinned directory descriptors, never follow links."""
    target = Path(os.path.abspath(target))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(target.anchor, flags)
    temp = ".tmp-" + uuid.uuid4().hex
    created = False
    try:
        for part in target.parts[1:-1]:
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                             os.O_NOFOLLOW, 0o600, dir_fd=fd)
        created = True
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(_message_bytes(payload))
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp, target.name, src_dir_fd=fd, dst_dir_fd=fd,
                follow_symlinks=False)
    finally:
        try:
            if created:
                os.unlink(temp, dir_fd=fd)
        finally:
            os.close(fd)


@contextlib.contextmanager
def _pin_windows_directory(directory, *, create=True):
    """Hold each ancestor open without delete sharing; reject reparse points."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_handle = kernel.CreateFileW
    open_handle.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                            wintypes.HANDLE]
    open_handle.restype = wintypes.HANDLE
    close_handle = kernel.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    class TagInfo(ctypes.Structure):
        _fields_ = [("attributes", wintypes.DWORD), ("tag", wintypes.DWORD)]

    get_info = kernel.GetFileInformationByHandleEx
    get_info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    get_info.restype = wintypes.BOOL
    invalid = ctypes.c_void_p(-1).value
    directory = Path(os.path.abspath(directory))
    handles = []
    try:
        for part in (*reversed(directory.parents), directory):
            if create and part != Path(part.anchor):
                try:
                    part.mkdir()
                except FileExistsError:
                    pass
            # Attribute-only access does not enforce share restrictions.
            # FILE_LIST_DIRECTORY participates in read/delete sharing.
            handle = open_handle(str(part), 0x81, 3, None, 3,
                                 0x02200000, None)
            if handle == invalid:
                raise ctypes.WinError(ctypes.get_last_error())
            handles.append(handle)
            info = TagInfo()
            if not get_info(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not info.attributes & 0x10 or info.attributes & 0x400:
                raise ValueError("linked or invalid custody directory")
        yield
    finally:
        for handle in reversed(handles):
            close_handle(handle)


def publish_json(target, payload):
    """Atomic publish that never overwrites an existing message."""
    if os.name == "posix":
        return _publish_json_posix(target, payload)
    target = Path(os.path.abspath(target))
    if os.name != "nt":
        raise OSError("unsupported atomic publication platform")
    with _pin_windows_directory(target.parent):
        temp = _write_temp(target.parent, payload)
        try:
            # A failed hardlink must never degrade to a check-then-replace race.
            # Unsupported filesystems fail closed; no partially visible target.
            try:
                os.link(temp, target)
            except FileExistsError:
                raise FileExistsError(f"refusing to overwrite {target}") from None
        finally:
            with contextlib.suppress(OSError):
                temp.unlink()


def write_json_atomic(target, payload):
    target = Path(target)
    temp = _write_temp(target.parent, payload)
    try:
        os.replace(temp, target)
    finally:
        with contextlib.suppress(OSError):
            temp.unlink()


def write_text_atomic(target, text):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.parent / (".tmp-" + uuid.uuid4().hex)
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, target)
    finally:
        with contextlib.suppress(OSError):
            temp.unlink()


@contextlib.contextmanager
def file_lock(path, timeout=60.0):
    """Shared filesystem directory mutex, including Windows/WSL DrvFS.

    Never steal a lock on timeout: a crashed owner requires offline recovery.
    All writers must use this protocol; mixed versions are unsupported.
    """
    path = Path(path)
    # Mutex acquisition requires an initialized parent; never create ancestors.
    # Hold native Windows ancestors without delete sharing throughout
    # acquisition, the critical section and release. Never recreate them here.
    if os.name == "nt":
        with _pin_windows_directory(path.parent, create=False):
            with _directory_mutex(path, timeout):
                yield
    elif os.name == "posix":
        with _open_mutex_parent(path.parent) as fd:
            with _directory_mutex(path, timeout, parent_fd=fd):
                yield
    else:
        raise OSError("unsupported mutex platform")


@contextlib.contextmanager
def _open_mutex_parent(directory):
    """Traverse existing ancestors without following symbolic links."""
    directory = Path(os.path.abspath(directory))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(directory.anchor, flags)
    try:
        for component in directory.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextlib.contextmanager
def _directory_mutex(path, timeout, parent_fd=None):
    guard = path.with_name(path.name + ".mutex")
    parent_identity = (os.fstat(parent_fd) if parent_fd is not None
                       else path.parent.lstat())

    def verify_identity(candidate, expected):
        current = candidate.lstat()
        if (not os.path.samestat(expected, current)
                or not candidate.is_dir() or candidate.is_symlink()
                or getattr(current, "st_file_attributes", 0) & 1024):
            raise RuntimeError("mutex parent custody changed")

    transient_failures = 0
    deadline = time.monotonic() + timeout
    while True:
        verify_identity(path.parent, parent_identity)
        try:
            if parent_fd is None:
                guard.mkdir()
            else:
                os.mkdir(guard.name, dir_fd=parent_fd)
        except FileNotFoundError:
            verify_identity(path.parent, parent_identity)
            transient_failures += 1
            if transient_failures > 3 or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise TimeoutError("directory mutex timeout: " + guard.name)
            time.sleep(0.05)
        else:
            # A successful mkdir is not sufficient if custody changed.
            # Preserve ambiguous guards for offline recovery.
            verify_identity(path.parent, parent_identity)
            guard_identity = (os.stat(guard.name, dir_fd=parent_fd, follow_symlinks=False)
                              if parent_fd is not None else guard.lstat())
            verify_identity(guard, guard_identity)
            verify_identity(path.parent, parent_identity)
            break
    try:
        yield
    finally:
        verify_identity(path.parent, parent_identity)
        verify_identity(guard, guard_identity)
        verify_identity(path.parent, parent_identity)
        if parent_fd is None:
            guard.rmdir()
        else:
            current = os.stat(guard.name, dir_fd=parent_fd, follow_symlinks=False)
            if not os.path.samestat(guard_identity, current):
                raise RuntimeError("mutex guard custody changed")
            os.rmdir(guard.name, dir_fd=parent_fd)


def message_filename(message):
    stamp = message["timestamp"].replace("-", "").replace(":", "")
    return f"{stamp}-{message['id']}.json"


def message_exists(root, message_id):
    directories = [broadcast_dir(root), *[inbox_dir(root, agent) for agent in load_agents(root)]]
    for directory in directories:
        if directory.is_dir() and any(directory.glob(f"*-{message_id}.json")):
            return True
    return False


def send_message(root, sender, recipient, message_type, subject, content,
                 priority="normal", references=None, correlation_id=None,
                 message_id=None):
    root = Path(root)
    validate_agent(sender, root)
    if message_type not in TYPES:
        raise ValueError("unsupported message type")
    if message_type == "broadcast":
        recipient = "*"
    else:
        validate_agent(recipient, root)
    message = {
        "schema": MESSAGE_SCHEMA,
        "id": message_id or str(uuid.uuid4()),
        "type": message_type,
        "sender": sender,
        "recipient": recipient,
        "timestamp": utc_now(),
        "priority": priority,
        "subject": subject,
        "content": content,
        "references": list(references or []),
        "correlation_id": correlation_id or str(uuid.uuid4()),
    }
    validate_message(message)
    with file_lock(root / ".messages.lock"):
        validate_agent(sender, root)
        if message_type != "broadcast":
            validate_agent(recipient, root)
        if message_exists(root, message["id"]):
            raise FileExistsError(f"message already published: {message['id']}")
        target_dir = broadcast_dir(root) if message_type == "broadcast" else inbox_dir(root, recipient)
        target = target_dir / message_filename(message)
        publish_json(target, message)
    touch_agent(root, sender)
    return message, target


def load_message(path):
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return validate_message(payload)


def message_paths(root, agent):
    for directory in (inbox_dir(root, agent), broadcast_dir(root)):
        if directory.is_dir():
            yield from sorted(directory.glob("*.json"))


def read_acks(root, agent):
    validate_agent(agent)
    path = acks_path(root, agent)
    if not path.exists():
        return {"schema": ACKS_SCHEMA, "agent": agent, "acks": {}}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(payload, dict) or payload.get("schema") != ACKS_SCHEMA
            or payload.get("agent") != agent or not isinstance(payload.get("acks"), dict)):
        raise ValueError(f"invalid ACK ledger for {agent}")
    return payload


def read_inbox(root, agent, include_acked=False):
    acks = read_acks(root, agent)["acks"]
    messages = {}
    invalid = []
    for path in message_paths(root, agent):
        try:
            message = load_message(path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            invalid.append({"path": str(path), "error": str(exc)})
            continue
        if not include_acked and message["id"] in acks:
            continue
        messages.setdefault(message["id"], message)
    rows = sorted(messages.values(), key=lambda item: (item["timestamp"], item["id"]))
    return rows, invalid


def find_message(root, agent, message_id):
    if not MESSAGE_ID.fullmatch(message_id or ""):
        raise ValueError("message id must be a UUID")
    for path in message_paths(root, agent):
        if path.name.endswith(f"-{message_id}.json"):
            return load_message(path)
    return None


def response_references(root):
    """Message ids already answered by a response, across every mailbox."""
    messages, _invalid = _all_messages(root)
    return {
        reference
        for message in messages.values() if message["type"] == "response"
        for reference in message["references"]
    }


def triage(messages, resolved_ids):
    """Classify and order pending mail: action, resolved dependency, informational."""
    rows = []
    for message in messages:
        if message["type"] in ACTIONABLE_TYPES:
            category = "resolved" if message["id"] in resolved_ids else "action"
        elif message["type"] == "response":
            category = "resolved"
        else:
            category = "informational"
        rows.append({**message, "category": category})
    return sorted(rows, key=lambda row: (
        CATEGORY_ORDER[row["category"]],
        PRIORITY_ORDER.get(row["priority"], 9),
        row["timestamp"],
        row["id"],
    ))


def triage_summary(rows):
    summary = {category: 0 for category in CATEGORY_ORDER}
    for row in rows:
        summary[row["category"]] += 1
    return summary


def read_state(root, agent):
    path = state_path(root, agent)
    if not path.exists():
        return default_state(agent)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("agent") != agent:
        raise ValueError(f"state belongs to another agent: {payload.get('agent')}")
    return validate_state(payload)


def _write_state_locked(root, agent, mutate):
    with file_lock(agent_dir(root, agent) / ".state.lock"):
        state = read_state(root, agent)
        mutate(state)
        state["updated_at"] = utc_now()
        validate_state(state)
        write_json_atomic(state_path(root, agent), state)
        return state


def touch_agent(root, agent):
    def mutate(state):
        state["last_activity"] = utc_now()
    return _write_state_locked(root, agent, mutate)


def update_state(root, agent, goal=None, task=None, blockers=None, clear_blockers=False,
                 checkpoint=None, worktree=None, responsibility=None):
    def mutate(state):
        if goal is not None:
            state["goal"] = goal
        if task is not None:
            state["task"] = task
        if clear_blockers:
            state["blockers"] = []
        if blockers:
            state["blockers"] = list(blockers)
        if checkpoint is not None:
            state["checkpoint"] = checkpoint
        if worktree is not None:
            state["worktree"] = worktree
        if responsibility is not None:
            state["responsibility"] = responsibility
        state["last_activity"] = utc_now()
    return _write_state_locked(root, agent, mutate)


def ack_message(root, agent, message_id, note=""):
    validate_agent(agent)
    if not MESSAGE_ID.fullmatch(message_id or ""):
        raise ValueError("message id must be a UUID")
    message = None
    with file_lock(agent_dir(root, agent) / ".acks.lock"):
        ledger = read_acks(root, agent)
        if message_id in ledger["acks"]:
            return {"status": "already-acked", "id": message_id, **ledger["acks"][message_id]}
        message = find_message(root, agent, message_id)
        if message is None:
            raise MessageNotFound(f"message not found in {agent}'s inbox: {message_id}")
        record = {
            "acked_at": utc_now(),
            "note": (note or "")[:500],
            "sender": message["sender"],
            "type": message["type"],
            "subject": message["subject"],
        }
        ledger["acks"][message_id] = record
        write_json_atomic(acks_path(root, agent), ledger)
    touch_agent(root, agent)
    if (message["type"] not in {"ack", "broadcast"}
            and message["sender"] in load_agents(root) and message["sender"] != agent):
        send_message(
            root, sender=agent, recipient=message["sender"], message_type="ack",
            subject=f"ACK {message_id}", content=note or "acknowledged",
            priority="low", references=[message_id],
            correlation_id=message["correlation_id"],
        )
    return {"status": "acked", "id": message_id, **record}


def wait_for_messages(root, agent, timeout=0.0, poll=0.5, maximum=5.0, actionable=False):
    started = time.monotonic()
    delay = poll
    while True:
        messages, invalid = read_inbox(root, agent)
        if actionable and messages:
            rows = triage(messages, response_references(root))
            messages = [row for row in rows if row["category"] != "informational"]
        elapsed = time.monotonic() - started
        if messages or timeout <= 0 or elapsed >= timeout:
            return messages, invalid, not messages and timeout > 0 and elapsed >= timeout
        time.sleep(min(delay, max(0.05, timeout - elapsed)))
        delay = min(delay * 1.5, maximum)


def board(root):
    rows = []
    for agent in load_agents(root):
        state = read_state(root, agent)
        messages, invalid = read_inbox(root, agent)
        rows.append({
            "agent": agent,
            "goal": state["goal"],
            "task": state["task"],
            "blockers": state["blockers"],
            "checkpoint": state["checkpoint"],
            "worktree": state["worktree"],
            "responsibility": state["responsibility"],
            "claimed": bool(state["worktree"] or state["responsibility"]),
            "last_activity": state["last_activity"],
            "unread": len(messages),
            "invalid": len(invalid),
        })
    return rows


def metrics(root, stale_seconds=STALE_STATE_SECONDS, now=None):
    """Aggregate-only observability payload for Control; never message bodies."""
    now = time.time() if now is None else now
    agents = []
    messages = {}
    invalid_total = 0
    stale = []
    for agent in load_agents(root):
        state = read_state(root, agent)
        ledger = read_acks(root, agent)["acks"]
        unread, invalid = read_inbox(root, agent)
        invalid_total += len(invalid)
        if state["last_activity"]:
            age = max(0.0, now - parse_timestamp(state["last_activity"]).timestamp())
            if age > stale_seconds:
                stale.append({"agent": agent, "age_seconds": round(age, 1),
                              "last_activity": state["last_activity"]})
        agents.append({
            "agent": agent,
            "unread": len(unread),
            "acked": len(ledger),
            "blockers": len(state["blockers"]),
            "task": state["task"],
            "last_activity": state["last_activity"],
        })
        for path in message_paths(root, agent):
            try:
                message = load_message(path)
            except (OSError, ValueError, json.JSONDecodeError):
                continue
            messages.setdefault(message["id"], message)
    by_type = {message_type: 0 for message_type in TYPES}
    for message in messages.values():
        by_type[message["type"]] += 1
    requests = [message for message in messages.values() if message["type"] == "request"]
    responses = {reference for message in messages.values()
                 if message["type"] == "response" for reference in message["references"]}
    acks = {reference for message in messages.values()
            if message["type"] == "ack" for reference in message["references"]}
    open_requests = [message["id"] for message in requests if message["id"] not in responses]
    acked_unanswered = [message["id"] for message in requests
                        if message["id"] in acks and message["id"] not in responses]
    return {
        "schema": "bakata-agent-bus-metrics-v1",
        "generated_at": utc_now(),
        "root": str(root),
        "agents": agents,
        "messages": {"total": len(messages), "by_type": by_type, "invalid": invalid_total},
        "dependencies": {
            "requests": len(requests),
            "open": len(open_requests),
            "acked_unanswered": len(acked_unanswered),
            "responses": by_type["response"],
            "resolved": len(requests) - len(open_requests),
            "open_ids": sorted(open_requests)[:20],
            "cycles": find_cycles(message_graph(messages)),
        },
        "stale": {"threshold_seconds": stale_seconds, "agents": stale},
        "blockers": by_type["blocker"],
        "handoffs": by_type["handoff"],
        "totals": {
            "unread": sum(row["unread"] for row in agents),
            "acked": sum(row["acked"] for row in agents),
            "blockers": sum(row["blockers"] for row in agents),
        },
    }


def message_graph(messages):
    """Directed reference graph over known message ids."""
    graph = {message_id: set() for message_id in messages}
    for message_id, message in messages.items():
        for reference in message["references"]:
            if reference in messages:
                graph[message_id].add(reference)
    return graph


def find_cycles(graph, limit=20):
    """Bounded DFS back-edge detection for malformed dependency graphs."""
    cycles = []
    visiting = set()
    visited = set()
    stack = []

    def visit(node):
        if len(cycles) >= limit or node in visited:
            return
        if node in visiting:
            cycles.append(stack[stack.index(node):] + [node])
            return
        visiting.add(node)
        stack.append(node)
        for neighbour in sorted(graph.get(node, ())):
            visit(neighbour)
        stack.pop()
        visiting.remove(node)
        visited.add(node)

    for node in sorted(graph):
        visit(node)
    return cycles


def _all_messages(root):
    messages = {}
    invalid = 0
    for agent in load_agents(root):
        for path in message_paths(root, agent):
            try:
                message = load_message(path)
            except (OSError, ValueError, json.JSONDecodeError):
                invalid += 1
                continue
            messages.setdefault(message["id"], message)
    return messages, invalid


def source_digest(root):
    """Deterministic digest of state and message identities (no bodies)."""
    digest = hashlib.sha256()
    for agent in load_agents(root):
        state = read_state(root, agent)
        digest.update(json.dumps({
            "agent": agent, "goal": state["goal"], "task": state["task"],
            "blockers": state["blockers"], "checkpoint": state["checkpoint"],
            "worktree": state["worktree"], "responsibility": state["responsibility"],
            "last_activity": state["last_activity"],
        }, sort_keys=True, ensure_ascii=False).encode("utf-8"))
        for message_id in sorted(read_acks(root, agent)["acks"]):
            digest.update(("ack:" + message_id).encode("utf-8"))
    messages, _invalid = _all_messages(root)
    for message_id in sorted(messages):
        digest.update(("msg:" + message_id).encode("utf-8"))
    return "sha256:" + digest.hexdigest()


def sanitize_text(value, limit=200):
    """Single-line, bounded, path-redacted text for the Control contract."""
    if value is None:
        return None
    text = " ".join(str(value).split())
    text = "".join(character for character in text
                   if ord(character) >= 32 and ord(character) != 127)
    text = re.sub(r"(?i)(?:[A-Z]:[\\/]|/mnt/|/home/|/srv/|/var/|/tmp/)[^\s;,'\"]+",
                  "<path>", text)
    return text[:limit] or None


def aggregate(root, active_sessions=None, stale_seconds=STALE_STATE_SECONDS, now=None,
              extended=False):
    """Control contract matching A1's strict consumer: flat fields, no bodies or paths."""
    now = time.time() if now is None else now
    sessions = active_sessions if isinstance(active_sessions, dict) else {}
    resolved = response_references(root)
    agents = []
    for agent in load_agents(root):
        state = read_state(root, agent)
        unread, _invalid = read_inbox(root, agent)
        session = sessions.get(agent)
        active = "unknown"
        if isinstance(session, dict) and isinstance(session.get("active"), bool):
            active = session["active"]
        if active is True and state["last_activity"] and isinstance(stale_seconds, (int, float)) \
                and not isinstance(stale_seconds, bool):
            # Honour stale_seconds: a claimed session whose last activity is
            # older than the threshold is not confirmed active.
            try:
                age = now - parse_timestamp(state["last_activity"]).timestamp()
            except (TypeError, ValueError, OverflowError):
                age = None
            if age is None or age > stale_seconds:
                active = "unknown"
        row = {
            "id": agent,
            "registered": bool(state["worktree"] or state["responsibility"]),
            "active_session": active,
            "responsibility": sanitize_text(state["responsibility"]),
            "goal": sanitize_text(state["goal"]),
            "task": sanitize_text(state["task"]),
            "blockers": len(state["blockers"]),
            "pending_messages": len(unread),
            "checkpoint": sanitize_text(state["checkpoint"]),
            "last_activity": state["last_activity"],
        }
        if extended:
            row["pending_triage"] = triage_summary(triage(unread, resolved))
        agents.append(row)
    counts = {
        "registered": sum(1 for row in agents if row["registered"]),
        "active": sum(1 for row in agents if row["active_session"] is True),
        "blockers": sum(row["blockers"] for row in agents),
        "pending_messages": sum(row["pending_messages"] for row in agents),
    }
    if extended:
        counts.update({
            "pending_action": sum(row["pending_triage"]["action"] for row in agents),
            "pending_resolved": sum(row["pending_triage"]["resolved"] for row in agents),
            "pending_informational": sum(
                row["pending_triage"]["informational"] for row in agents),
        })
    return {
        "schema": "bakata-bab-aggregate-v1",
        "generated_at": int(now),
        "source_digest": source_digest(root).split(":", 1)[1],
        "agents": agents,
        "counts": counts,
    }


def protocol_payload(agents=None):
    return {
        "schema": PROTOCOL_SCHEMA,
        "version": 1,
        "agents": list(agents or DEFAULT_AGENTS),
        "message_schema": MESSAGE_SCHEMA,
        "types": list(TYPES),
        "priorities": list(PRIORITIES),
        "rules": [
            "Messages are immutable: never edit or overwrite a published JSON file.",
            "No secrets, credentials or PII: the bus is not a credential or authorization store.",
            "Operator approvals and GitHub records remain mandatory for production changes.",
            "ACK before acting on a request; do not send arbitrary commands for execution.",
            "Use correlation_id to group request/response/ack chains and references for dependencies.",
        ],
        "checkpoints": [
            "at session start",
            "when a task finishes",
            "when CI completes",
            "when a blocker is found or cleared",
            "before pausing or handing off",
        ],
        "commands": {
            "init": "python scripts/bab.py init",
            "agents": "python scripts/bab.py agents list",
            "workspace": "python scripts/bab.py workspace board",
            "send": "python scripts/bab.py send --from A1 --to A2 --type request --subject ... --content ...",
            "inbox": "python scripts/bab.py inbox --agent A2",
            "wait": "python scripts/bab.py wait --agent A2 --timeout 60",
            "ack": "python scripts/bab.py ack --agent A2 <message-id>",
            "status": "python scripts/bab.py status --agent A1 --goal ... --task ...",
            "board": "python scripts/bab.py board",
            "metrics": "python scripts/bab.py metrics --json",
            "aggregate": "python scripts/bab.py aggregate --output control-bab.json",
            "broadcast": "python scripts/bab.py broadcast --from A1 --subject ... --content ...",
        },
    }


def protocol_markdown(agents=None):
    payload = protocol_payload(agents)
    lines = [
        "# Bakatá Agent Bus (BAB)",
        "",
        f"Protocol version: {payload['version']}",
        f"Agents: {', '.join(payload['agents'])}",
        f"Message schema: `{payload['message_schema']}`",
        "",
        "## Message fields",
        "",
        "`schema`, `id` (UUID), `type`, `sender`, `recipient`, `timestamp` (UTC),",
        "`priority`, `subject`, `content`, `references` and `correlation_id`.",
        "",
        "## Types and priorities",
        "",
        "Types: " + ", ".join(payload["types"]),
        "Priorities: " + ", ".join(payload["priorities"]),
        "",
        "## Rules",
        "",
        *[f"- {rule}" for rule in payload["rules"]],
        "",
        "## Checkpoints",
        "",
        *[f"- {point}" for point in payload["checkpoints"]],
        "",
        "## Commands",
        "",
        "```powershell",
        *payload["commands"].values(),
        "```",
        "",
    ]
    return "\n".join(lines)


def adoption_readme():
    return """# Bakatá Agent Bus (BAB)

Shared asynchronous mailbox for the authorized Bakatá agent identities
(A1-A5 by default; add another, for example A6 Payments & Checkout, with
`bab agents add A6 --name "Payments & Checkout"`). This directory
is independent of git worktrees. Never store secrets, credentials or PII here,
and never treat a bus message as production authorization.

## Adopt (each agent, in its own worktree)

PowerShell (Windows):

```powershell
git fetch origin; git merge origin/main
. .\\scripts\\dev_env.ps1
python scripts\\bab.py init
python scripts\\bab.py status --agent A1 --worktree "$PWD" --responsibility "role" --goal "goal"
python scripts\\bab.py inbox --agent A1
```

WSL / Linux:

```sh
git fetch origin && git merge origin/main
source scripts/dev_env.sh
python3 scripts/bab.py init
python3 scripts/bab.py status --agent A1 --worktree "$PWD" --responsibility "role" --goal "goal"
python3 scripts/bab.py inbox --agent A1
```

Replace A1 with your agent ID (for example A1 or A6). There is no verified
agent-number to worktree mapping: declare your worktree with `status` when you
connect.

## Checkpoints

Check your inbox at session start, task end, CI completion, when a blocker is
found or cleared, and before pausing or handing off.

## Commands

```
python scripts/bab.py send --from A1 --to A2 --type request --subject "..." --content "..."
python scripts/bab.py inbox --agent A2
python scripts/bab.py wait --agent A2 --timeout 60
python scripts/bab.py ack --agent A2 <message-id>
python scripts/bab.py broadcast --from A1 --subject "..." --content "..."
python scripts/bab.py board
python scripts/bab.py metrics --json
```

`wait` uses bounded backoff and exits 3 on timeout. Messages are immutable;
ACK them instead of editing or deleting them.
"""


def repair_stale_temps(root, max_age=STALE_TEMP_SECONDS):
    removed = []
    cutoff = time.time() - max_age
    directories = [broadcast_dir(root)] + [inbox_dir(root, agent) for agent in load_agents(root)] \
        + [agent_dir(root, agent) for agent in load_agents(root)]
    for directory in directories:
        if not directory.is_dir():
            continue
        for path in directory.glob(".tmp-*"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed.append(str(path))
            except OSError:
                continue
    return removed


def init_bus(root=None, allow_worktree=False, agents=None):
    root = validate_root(resolve_root(root), allow_worktree)
    root.mkdir(parents=True, exist_ok=True)
    created = []
    if agents:
        for agent in agents:
            if add_agent(root, agent)["added"]:
                created.append(str(agents_path(root)))
    elif not agents_path(root).exists():
        with file_lock(root / ".agents.lock"):
            if not agents_path(root).exists():
                _write_agents(root, list(DEFAULT_AGENTS), {})
                created.append(str(agents_path(root)))
    registered = load_agents(root)
    protocol_json = root / "PROTOCOL.json"
    if not protocol_json.exists():
        publish_json(protocol_json, protocol_payload(registered))
        created.append(str(protocol_json))
    protocol_md = root / "PROTOCOL.md"
    if not protocol_md.exists():
        write_text_atomic(protocol_md, protocol_markdown(registered))
        created.append(str(protocol_md))
    readme = root / "README.md"
    if not readme.exists():
        write_text_atomic(readme, adoption_readme())
        created.append(str(readme))
    broadcast_dir(root).mkdir(parents=True, exist_ok=True)
    for agent in registered:
        inbox_dir(root, agent).mkdir(parents=True, exist_ok=True)
        if not state_path(root, agent).exists():
            write_json_atomic(state_path(root, agent), default_state(agent))
            created.append(str(state_path(root, agent)))
    repaired = repair_stale_temps(root)
    return {"root": str(root), "agents": list(registered), "created": created,
            "repaired": repaired}


def _content(args):
    if args.content_file:
        if str(args.content_file) == "-":
            return sys.stdin.read()
        return Path(args.content_file).read_text(encoding="utf-8")
    return args.content


def _print_inbox(messages, invalid, as_json):
    if as_json:
        print(json.dumps({"messages": messages, "invalid": invalid,
                          "summary": triage_summary(messages) if messages and "category" in messages[0]
                          else None},
                         indent=2, sort_keys=True, ensure_ascii=False))
        return
    for message in messages:
        prefix = f"[{message['category']:<13}] " if "category" in message else ""
        print(f"{prefix}[{message['priority']:<6}] {message['timestamp']} "
              f"{message['sender']}->{message['recipient']} {message['type']:<8} "
              f"{message['id'][:8]} {message['subject']}")
    if not messages:
        print("(no unread messages)")
    for item in invalid:
        print(f"invalid: {item['path']}: {item['error']}", file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    root_parent = argparse.ArgumentParser(add_help=False)
    root_parent.add_argument("--root", type=Path,
                             help=f"bus root (default: {ROOT_ENV} or $HOME/Documents/Bakata-Agent-Bus)")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init", parents=[root_parent],
                                       help="create the shared bus structure")
    init_parser.add_argument("--allow-worktree", action="store_true")

    send_parser = subparsers.add_parser("send", parents=[root_parent],
                                       help="send a direct message")
    send_parser.add_argument("--from", dest="sender", required=True)
    send_parser.add_argument("--to", dest="recipient", required=True)
    send_parser.add_argument("--type", default="request", choices=TYPES)
    send_parser.add_argument("--priority", default="normal", choices=PRIORITIES)
    send_parser.add_argument("--subject", required=True)
    send_parser.add_argument("--content")
    send_parser.add_argument("--content-file", type=Path)
    send_parser.add_argument("--reference", action="append", default=[])
    send_parser.add_argument("--correlation-id")

    inbox_parser = subparsers.add_parser("inbox", parents=[root_parent],
                                        help="list unread messages")
    inbox_parser.add_argument("--agent", required=True)
    inbox_parser.add_argument("--all", action="store_true", help="include acknowledged messages")
    inbox_parser.add_argument("--limit", type=int)
    inbox_parser.add_argument("--triage", action="store_true",
                              help="classify action/resolved/informational and prioritize")
    inbox_parser.add_argument("--json", action="store_true")

    wait_parser = subparsers.add_parser("wait", parents=[root_parent],
                                       help="bounded wait for the next message")
    wait_parser.add_argument("--agent", required=True)
    wait_parser.add_argument("--timeout", type=float, default=60)
    wait_parser.add_argument("--actionable", action="store_true",
                             help="ignore pure ACK/broadcast messages")
    wait_parser.add_argument("--json", action="store_true")

    ack_parser = subparsers.add_parser("ack", parents=[root_parent],
                                      help="acknowledge a message (idempotent)")
    ack_parser.add_argument("--agent", required=True)
    ack_parser.add_argument("message_id", nargs="?")
    ack_parser.add_argument("--informational", action="store_true",
                            help="ACK every unread ack/broadcast message")
    ack_parser.add_argument("--note", default="")

    status_parser = subparsers.add_parser("status", parents=[root_parent],
                                         help="read or update an agent state")
    status_parser.add_argument("--agent", required=True)
    status_parser.add_argument("--goal")
    status_parser.add_argument("--task")
    status_parser.add_argument("--blocker", action="append", default=[])
    status_parser.add_argument("--clear-blockers", action="store_true")
    status_parser.add_argument("--checkpoint")
    status_parser.add_argument("--worktree")
    status_parser.add_argument("--responsibility")
    status_parser.add_argument("--json", action="store_true")

    board_parser = subparsers.add_parser("board", parents=[root_parent],
                                        help="show every agent state and unread count")
    board_parser.add_argument("--json", action="store_true")

    metrics_parser = subparsers.add_parser("metrics", parents=[root_parent],
                                          help="aggregate observability metrics for Control")
    metrics_parser.add_argument("--json", action="store_true")
    metrics_parser.add_argument("--stale-seconds", type=float, default=STALE_STATE_SECONDS)
    aggregate_parser = subparsers.add_parser("aggregate", parents=[root_parent],
                                           help="sanitized aggregate for the Control portal")
    aggregate_parser.add_argument("--output", type=Path)
    aggregate_parser.add_argument("--active-sessions", type=Path,
                                  help="JSON map agent -> {session_id, active}")
    aggregate_parser.add_argument("--extended", action="store_true",
                                  help="add pending triage indicators (proposed v1.1)")

    agents_parser = subparsers.add_parser("agents", parents=[root_parent],
                                         help="manage authorized agent identities")
    agents_sub = agents_parser.add_subparsers(dest="agents_command", required=True)
    agents_sub.add_parser("list", help="list authorized identities")
    agents_add = agents_sub.add_parser("add", help="authorize an identity and create its mailbox")
    agents_add.add_argument("agent")
    agents_add.add_argument("--name", default="")
    agents_remove = agents_sub.add_parser("remove", help="remove an identity without history")
    agents_remove.add_argument("agent")

    workspace_parser = subparsers.add_parser(
        "workspace", parents=[root_parent],
        help="tasks, claims, checkpoints and the central coordination view")
    workspace_parser.add_argument("arguments", nargs=argparse.REMAINDER)

    broadcast_parser = subparsers.add_parser("broadcast", parents=[root_parent],
                                            help="send one message to every agent")
    broadcast_parser.add_argument("--from", dest="sender", required=True)
    broadcast_parser.add_argument("--priority", default="normal", choices=PRIORITIES)
    broadcast_parser.add_argument("--subject", required=True)
    broadcast_parser.add_argument("--content")
    broadcast_parser.add_argument("--content-file", type=Path)
    broadcast_parser.add_argument("--correlation-id")

    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        if args.command == "init":
            result = init_bus(args.root, args.allow_worktree)
            print(json.dumps(result, indent=2, sort_keys=True))
            print("\nNext: set --worktree/--responsibility in 'status' for each agent,")
            print("then run 'inbox' at the documented checkpoints.")
            return 0
        root = resolve_root(args.root)
        if args.command == "workspace":
            import bab_workspace
            return bab_workspace.main(args.arguments, root=root)
        if args.command == "agents":
            if args.agents_command == "list":
                print(json.dumps({"agents": list(load_agents(root)),
                                  "names": agent_names(root)},
                                 indent=2, sort_keys=True))
            elif args.agents_command == "add":
                print(json.dumps(add_agent(root, args.agent, args.name),
                                 indent=2, sort_keys=True))
            elif args.agents_command == "remove":
                print(json.dumps(remove_agent(root, args.agent),
                                 indent=2, sort_keys=True))
            return 0
        if args.command in {"inbox", "wait", "ack", "status"}:
            validate_agent(args.agent, root)
        if args.command in {"send", "broadcast"}:
            validate_agent(args.sender, root)
        if args.command == "send":
            validate_agent(args.recipient, root)
        if args.command == "send":
            message, path = send_message(
                root, args.sender, args.recipient, args.type, args.subject, _content(args),
                priority=args.priority, references=args.reference,
                correlation_id=args.correlation_id,
            )
            print(f"sent {message['id']} {message['sender']}->{message['recipient']} "
                  f"({message['type']}) {message['subject']}")
            print(str(path))
            return 0
        if args.command == "broadcast":
            message, path = send_message(
                root, args.sender, "*", "broadcast", args.subject, _content(args),
                priority=args.priority, correlation_id=args.correlation_id,
            )
            print(f"broadcast {message['id']} from {message['sender']} {message['subject']}")
            print(str(path))
            return 0
        if args.command == "inbox":
            messages, invalid = read_inbox(root, args.agent, include_acked=args.all)
            if args.triage:
                messages = triage(messages, response_references(root))
            if args.limit is not None:
                messages = messages[:max(0, args.limit)]
            _print_inbox(messages, invalid, args.json)
            return 0
        if args.command == "wait":
            messages, invalid, timed_out = wait_for_messages(
                root, args.agent, args.timeout, actionable=args.actionable)
            _print_inbox(messages, invalid, args.json)
            return 3 if timed_out else 0
        if args.command == "ack":
            if args.informational:
                messages, _invalid = read_inbox(root, args.agent)
                targets = [message for message in messages
                           if message["type"] in INFORMATIONAL_TYPES]
                results = [ack_message(root, args.agent, message["id"], args.note)
                           for message in targets]
                print(json.dumps({"acked": [row["id"] for row in results],
                                  "count": len(results)}, indent=2, sort_keys=True))
                return 0
            if not args.message_id:
                parser.error("ack requires a message id or --informational")
            result = ack_message(root, args.agent, args.message_id, args.note)
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0
        if args.command == "status":
            updates = (args.goal is not None or args.task is not None or args.blocker
                       or args.clear_blockers or args.checkpoint is not None
                       or args.worktree is not None or args.responsibility is not None)
            if updates:
                state = update_state(
                    root, args.agent, goal=args.goal, task=args.task,
                    blockers=args.blocker, clear_blockers=args.clear_blockers,
                    checkpoint=args.checkpoint, worktree=args.worktree,
                    responsibility=args.responsibility,
                )
            else:
                state = read_state(root, args.agent)
            if args.json:
                print(json.dumps(state, indent=2, sort_keys=True))
            else:
                print(f"agent:          {state['agent']}")
                print(f"goal:           {state['goal'] or '-'}")
                print(f"task:           {state['task'] or '-'}")
                print(f"blockers:       {', '.join(state['blockers']) or '-'}")
                print(f"checkpoint:     {state['checkpoint'] or '-'}")
                print(f"worktree:       {state['worktree'] or '-'}")
                print(f"responsibility: {state['responsibility'] or '-'}")
                print(f"last activity:  {state['last_activity'] or '-'}")
            return 0
        if args.command == "board":
            rows = board(root)
            if args.json:
                print(json.dumps({"agents": rows}, indent=2, sort_keys=True))
            else:
                print(f"{'agent':<6} {'reg':>3} {'unread':>6} {'blockers':>8} "
                      f"{'last activity':<21} worktree / task")
                for row in rows:
                    identity = row["worktree"] or row["task"] or "-"
                    print(f"{row['agent']:<6} {('yes' if row['claimed'] else 'no'):>3} "
                          f"{row['unread']:>6} {len(row['blockers']):>8} "
                          f"{row['last_activity'] or '-':<21} {identity}")
                print(f"\nregistered: {sum(1 for row in rows if row['claimed'])}/{len(rows)}")
            return 0
        if args.command == "metrics":
            payload = metrics(root, stale_seconds=args.stale_seconds)
            if args.json:
                print(json.dumps(payload, indent=2, sort_keys=True))
            else:
                print(f"messages: {payload['messages']['total']} "
                      f"({', '.join(f'{key}={value}' for key, value in payload['messages']['by_type'].items() if value)})")
                print(f"dependencies: requests={payload['dependencies']['requests']} "
                      f"open={payload['dependencies']['open']} "
                      f"acked_unanswered={payload['dependencies']['acked_unanswered']}")
                print(f"blockers={payload['blockers']} handoffs={payload['handoffs']}")
                print(f"cycles={len(payload['dependencies']['cycles'])} "
                      f"stale_agents={len(payload['stale']['agents'])}")
                for row in payload["agents"]:
                    print(f"  {row['agent']} unread={row['unread']} acked={row['acked']} "
                          f"blockers={row['blockers']} last={row['last_activity'] or '-'}")
            return 0
        if args.command == "aggregate":
            active = {}
            load_error = None
            if args.active_sessions:
                try:
                    active = json.loads(args.active_sessions.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    load_error = str(exc)
            if load_error:
                print("active-sessions: " + load_error, file=sys.stderr)
            payload = aggregate(root, active_sessions=active, extended=args.extended)
            if args.output:
                write_json_atomic(args.output, payload)
            print(json.dumps(payload, indent=2, sort_keys=True))
            return 0
    except TimeoutError as exc:
        print(f"BAB lock timeout: {exc}", file=sys.stderr)
        return 1
    except MessageNotFound as exc:
        print(f"BAB: {exc}", file=sys.stderr)
        return 4
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"BAB failed: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())

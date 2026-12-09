#!/usr/bin/env python3
"""Shared helpers for the Bakatá local developer toolkit.

Standard library only: every OpenCode/Codex checkout on Windows, WSL or Linux
can import this module without a virtual environment.
"""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
CACHE_ENV = "BAKATA_CACHE_DIR"
SANDBOX_ENV = "BAKATA_SANDBOX_DIR"
EVIDENCE_ENV = "BAKATA_EVIDENCE_DIR"
LOCK_ENV = "BAKATA_LOCK_DIR"
SLOTS_ENV = "BAKATA_TEST_SLOTS"

GIB = 1024 ** 3
GIT_OVERRIDE_VARS = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_PREFIX",
)


def sanitized_env(base=None):
    """Drop inherited git overrides so a test cannot write into the caller's repo."""
    merged = dict(os.environ if base is None else base)
    for key in GIT_OVERRIDE_VARS:
        merged.pop(key, None)
    return merged


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cache_root():
    return Path(os.environ.get(CACHE_ENV, ROOT / ".cache" / "bakata"))


def sandbox_root():
    return Path(os.environ.get(SANDBOX_ENV, ROOT / ".sandbox"))


def evidence_root():
    return Path(os.environ.get(EVIDENCE_ENV, ROOT / "qa" / "reports" / "dev-toolkit"))


def lock_root():
    """Machine-wide heavy-suite slots so all worktrees coordinate RAM use."""
    override = os.environ.get(LOCK_ENV)
    if override:
        return Path(override)
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "Bakata" / "slots"
    base = os.environ.get("XDG_RUNTIME_DIR") or str(Path.home() / ".cache")
    return Path(base) / "bakata-slots"


def which(name):
    return shutil.which(name)


def run_capture(command, cwd=None, timeout=120, env=None):
    """Run a command without a shell; never raises for missing tools/timeouts."""
    command = [str(part) for part in command]
    merged_env = sanitized_env()
    if env:
        merged_env.update({str(key): str(value) for key, value in env.items()})
    try:
        proc = subprocess.run(
            command, cwd=str(cwd or ROOT), env=merged_env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        return {
            "command": command,
            "returncode": proc.returncode,
            "stdout": proc.stdout.strip(),
            "stderr": proc.stderr.strip(),
        }
    except FileNotFoundError:
        return {"command": command, "returncode": 127, "stdout": "", "stderr": "not found"}
    except subprocess.TimeoutExpired:
        return {"command": command, "returncode": 124, "stdout": "", "stderr": f"timeout after {timeout}s"}


def first_line(text, limit=200):
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    return line[:limit]


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp-" + str(os.getpid()))
    temporary.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)
    return path


def read_env_file(path):
    values = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("'\"")
    return values


def write_env_file(path, values, header=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"# {header}"] if header else []
    for key in values:
        lines.append(f"{key}={values[key]}")
    temporary = path.with_name(path.name + ".tmp-" + str(os.getpid()))
    temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return path


def memory_bytes():
    if os.name == "nt":
        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong),
                ("memory_load", ctypes.c_ulong),
                ("total_phys", ctypes.c_ulonglong),
                ("avail_phys", ctypes.c_ulonglong),
                ("total_page", ctypes.c_ulonglong),
                ("avail_page", ctypes.c_ulonglong),
                ("total_virtual", ctypes.c_ulonglong),
                ("avail_virtual", ctypes.c_ulonglong),
                ("avail_extended_virtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.length = ctypes.sizeof(MemoryStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.total_phys), int(status.avail_phys)
        return 0, 0
    try:
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        available = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_AVPHYS_PAGES")
        return int(total), int(available)
    except (ValueError, OSError, AttributeError):
        return 0, 0


def default_slots(ram_bytes=None, cpu_count=None):
    """Heavy-suite slots sized for the workstation class, not the core count alone."""
    if ram_bytes is None:
        ram_bytes, _ = memory_bytes()
    if cpu_count is None:
        cpu_count = os.cpu_count() or 1
    ram_gb = ram_bytes / GIB
    if ram_gb >= 48:
        by_ram = 4
    elif ram_gb >= 24:
        by_ram = 3
    elif ram_gb >= 14:
        by_ram = 2
    else:
        by_ram = 1
    return max(1, min(by_ram, max(1, cpu_count // 4)))


def port_free(port, host="127.0.0.1"):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, int(port)))
        except OSError:
            return False
    return True


def disk_free_bytes(path=ROOT):
    try:
        return shutil.disk_usage(str(path)).free
    except OSError:
        return 0


def human_bytes(value):
    value = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(value) < 1024 or unit == "TiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TiB"


def tracked_crlf_files(root=ROOT):
    """Tracked text files whose index is LF but whose working tree is CRLF."""
    try:
        raw = subprocess.check_output(
            ["git", "ls-files", "--eol", "-z"], cwd=str(root),
            stderr=subprocess.DEVNULL, timeout=60, env=sanitized_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return []
    paths = []
    for row in raw.split(b"\0"):
        if not row or b"w/crlf" not in row or b"i/lf" not in row:
            continue
        header, separator, path = row.partition(b"\t")
        if not separator or not path or b" attr/-text" in header:
            continue
        paths.append(os.fsdecode(path))
    return sorted(paths)


def normalize_crlf(root=ROOT, dry_run=False):
    """Rewrite CRLF working-tree copies to LF without touching the git index.

    Safe because only files whose index is already LF are considered and files
    containing NUL bytes are skipped.
    """
    changed = []
    root = Path(root)
    for relative in tracked_crlf_files(root):
        path = root / relative
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        if b"\0" in raw or b"\r\n" not in raw:
            continue
        if not dry_run:
            path.write_bytes(raw.replace(b"\r\n", b"\n"))
        changed.append(relative)
    return changed


def print_env_exports(values, shell):
    if shell == "powershell":
        for key, value in values.items():
            escaped = str(value).replace("'", "''")
            print(f"$env:{key} = '{escaped}'")
    elif shell == "bash":
        for key, value in values.items():
            escaped = str(value).replace("'", "'\"'\"'")
            print(f"export {key}='{escaped}'")
    else:
        print(json.dumps(values, indent=2, sort_keys=True))


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "normalize-eol":
        dry_run = "--dry-run" in sys.argv
        changed = normalize_crlf(dry_run=dry_run)
        print(json.dumps({"dry_run": dry_run, "changed": changed}, indent=2))
        return 0
    print("usage: dev_common.py normalize-eol [--dry-run]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

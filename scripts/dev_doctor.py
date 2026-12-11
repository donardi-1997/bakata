#!/usr/bin/env python3
"""Reproducible diagnosis of the local Bakatá developer environment.

Checks tools, PATH freshness, Docker/WSL availability, checkout line endings,
resources and sandbox ports. It never starts or stops containers and never
changes global git settings. ``--fix-path`` only appends existing tool
directories to the user PATH (with a backup); ``--fix-eol`` only rewrites
working-tree copies whose git index is already LF.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys

import dev_common as common

try:
    import dev_cache
except ImportError:  # pragma: no cover - the module lives next to this file
    dev_cache = None

STATUS_ORDER = {"fail": 0, "warn": 1, "ok": 2, "info": 3}
VERSION = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")


@dataclass(frozen=True)
class ToolSpec:
    name: str
    required: bool = False
    minimum: tuple = ()
    version_args: tuple = ("--version",)
    install: str = ""
    purpose: str = ""


TOOLS = (
    ToolSpec("git", True, (2, 30), install="winget install --id Git.Git -e"),
    ToolSpec("python", True, (3, 10), install="winget install --id Python.Python.3.12 -e"),
    ToolSpec("docker", True, (24, 0), install="winget install --id Docker.DockerDesktop -e"),
    ToolSpec("node", True, (20, 0), install="winget install --id OpenJS.NodeJS.LTS -e"),
    ToolSpec("php", True, (8, 1), install="winget install --id PHP.PHP.8.3 -e"),
    ToolSpec("gh", False, install="winget install --id GitHub.cli -e",
             purpose="Full CI dispatch/watch"),
    ToolSpec("uv", False, install="winget install --id astral-sh.uv -e",
             purpose="isolated Python tool environments"),
    ToolSpec("ruff", False, install="uv tool install ruff",
             purpose="fast Python lint/format"),
    ToolSpec("rg", False, install="winget install --id BurntSushi.ripgrep.MSVC -e",
             purpose="repository search"),
    ToolSpec("fd", False, install="winget install --id sharkdp.fd -e",
             purpose="fast file discovery"),
    ToolSpec("jq", False, install="winget install --id jqlang.jq -e",
             purpose="JSON evidence inspection"),
    ToolSpec("trivy", False, install="winget install --id AquaSecurity.Trivy -e",
             purpose="dependency and secret scanning"),
    ToolSpec("zizmor", False, install="uv tool install zizmor",
             purpose="GitHub Actions security audit"),
    ToolSpec("actionlint", False, install="winget install --id rhysd.actionlint -e",
             purpose="workflow syntax and shell checks"),
    ToolSpec("composer", False, install="php scripts/dev_bootstrap_tools.py --install composer",
             purpose="PHP dependency management"),
    ToolSpec("wsl", False, install="wsl --install",
             purpose="POSIX parity shell", version_args=("--version",)),
)

SANDBOX_PORT_KEYS = ("WP_PORT", "MAILPIT_HTTP_PORT", "MAILPIT_SMTP_PORT")
STORE_PORT = 8080
IMAGE_LINE = re.compile(r"^\s*image:\s*([^\s#]+)")


def discovered_sandbox_ports(root=None):
    root = Path(root) if root is not None else common.sandbox_root()
    result = {}
    if not root.exists():
        return result
    for directory in sorted(root.iterdir()):
        env_file = directory / ".env"
        if not directory.is_dir() or not env_file.exists():
            continue
        values = common.read_env_file(env_file)
        allocated = tuple(
            int(values[key]) for key in SANDBOX_PORT_KEYS
            if values.get(key, "").isdigit()
        )
        if allocated:
            result[directory.name] = allocated
    return result


def compose_files(repo):
    repo = Path(repo)
    paths = set(repo.glob("compose*.yaml"))
    for parent in ("services", "infra"):
        base = repo / parent
        if base.exists():
            paths.update(base.rglob("compose*.yaml"))
    return sorted(paths)


def unpinned_images(paths):
    findings = []
    for path in paths:
        try:
            lines = Path(path).read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for number, line in enumerate(lines, 1):
            match = IMAGE_LINE.match(line)
            if not match:
                continue
            image = match.group(1).strip("'\"")
            if image.startswith("$"):
                continue
            reference = image.rsplit("/", 1)[-1]
            if "@sha256:" in image or (":" in reference and not reference.endswith(":latest")):
                continue
            findings.append({"file": str(Path(path)), "line": number, "image": image})
    return findings


@dataclass
class Check:
    name: str
    status: str
    detail: str
    hint: str = ""


def parse_version(text):
    match = VERSION.search(text or "")
    if not match:
        return ()
    return tuple(int(part) for part in match.groups() if part is not None)


def version_at_least(observed, minimum):
    if not minimum:
        return True
    if not observed:
        return False
    width = max(len(observed), len(minimum))
    left = tuple(observed) + (0,) * (width - len(observed))
    right = tuple(minimum) + (0,) * (width - len(minimum))
    return left >= right


def path_entries(value):
    return [entry for entry in (value or "").split(os.pathsep) if entry]


def dedupe_paths(entries, windows=None):
    windows = os.name == "nt" if windows is None else windows
    seen = set()
    result = []
    for entry in entries:
        key = entry.casefold() if windows else entry
        if key in seen:
            continue
        seen.add(key)
        result.append(entry)
    return result


def missing_entries(existing, current, windows=None):
    current_keys = {
        entry.casefold() if (os.name == "nt" if windows is None else windows) else entry
        for entry in current
    }
    return [
        entry for entry in existing
        if (entry.casefold() if (os.name == "nt" if windows is None else windows) else entry)
        not in current_keys
    ]


def summarize(checks, strict=False):
    counts = {status: 0 for status in STATUS_ORDER}
    for check in checks:
        counts[check.status] = counts.get(check.status, 0) + 1
    if counts["fail"]:
        exit_code = 1
    elif strict and counts["warn"]:
        exit_code = 2
    else:
        exit_code = 0
    return {"counts": counts, "exit_code": exit_code, "strict": strict}


def render(checks, summary):
    width = max((len(check.name) for check in checks), default=0)
    lines = ["Bakatá developer environment", ""]
    for check in sorted(checks, key=lambda item: (STATUS_ORDER.get(item.status, 9), item.name)):
        lines.append(f"[{check.status:<4}] {check.name:<{width}}  {ascii_safe(check.detail)}")
        if check.hint:
            lines.append(f"         {'':<{width}}  -> {ascii_safe(check.hint)}")
    counts = summary["counts"]
    lines += [
        "",
        f"Summary: {counts.get('ok', 0)} ok, {counts.get('warn', 0)} warn, "
        f"{counts.get('fail', 0)} fail, {counts.get('info', 0)} info"
        + (" (strict)" if summary["strict"] else ""),
    ]
    return "\n".join(lines)


def ascii_safe(text):
    """Console output must survive Windows cp1252 and UTF-16 tool output."""
    return str(text).replace("\x00", "").encode("ascii", "replace").decode("ascii")


def probe_tool(spec, which, runner):
    path = which(spec.name)
    if not path:
        status = "fail" if spec.required else "warn"
        hint = spec.install or "install this tool"
        return Check(spec.name, status, "missing" + (f" ({spec.purpose})" if spec.purpose else ""), hint)
    result = runner([path, *spec.version_args], timeout=20)
    text = result["stdout"] or result["stderr"]
    observed = parse_version(text)
    version = ".".join(str(part) for part in observed) if observed else common.first_line(text, 80) or "unknown"
    if not version_at_least(observed, spec.minimum):
        minimum = ".".join(str(part) for part in spec.minimum)
        return Check(spec.name, "fail" if spec.required else "warn",
                     f"{version} at {path} (needs >= {minimum})", spec.install)
    return Check(spec.name, "ok", f"{version}  {path}")


def core_worktree_check(value, platform_name):
    """A POSIX core.worktree makes a Windows checkout unreadable."""
    value = (value or "").strip()
    windows = platform_name.startswith("win")
    if not value:
        return Check("git-core-worktree", "ok", "core.worktree is not set")
    if windows and value.startswith("/"):
        return Check(
            "git-core-worktree", "fail", f"core.worktree={value} (POSIX path on Windows)",
            "git config --show-origin --get core.worktree; unset it in its own scope "
            "(coordinate before editing shared config)",
        )
    if windows and not re.match(r"^[A-Za-z]:[\\/]|^\\\\", value):
        return Check(
            "git-core-worktree", "warn", f"core.worktree={value} (relative/non-Windows path)",
            "prefer leaving core.worktree unset in linked worktrees",
        )
    return Check("git-core-worktree", "info", f"core.worktree={value}")


def dotgit_check(text, platform_name):
    """A linked-worktree .git file must not point Windows git at /mnt."""
    text = (text or "").strip()
    if not text:
        return Check("git-dotgit", "ok", "standard .git directory")
    windows = platform_name.startswith("win")
    if windows and "/mnt/" in text.replace("\\", "/"):
        return Check(
            "git-dotgit", "fail", common.first_line(text),
            "repair the worktree gitdir; Windows git cannot follow a /mnt path",
        )
    return Check("git-dotgit", "ok", common.first_line(text))


def path_audit(repo, process_path, user_path, windows=None):
    windows = os.name == "nt" if windows is None else windows
    process = dedupe_paths(path_entries(process_path), windows)
    user = dedupe_paths(path_entries(user_path), windows)
    stale = [entry for entry in user if Path(entry).exists() and entry not in process]
    candidate_dirs = []
    if windows:
        for variable in ("LOCALAPPDATA", "USERPROFILE", "APPDATA"):
            base = os.environ.get(variable)
            if not base:
                continue
            if variable == "LOCALAPPDATA":
                candidate_dirs.append(str(Path(base) / "Microsoft" / "WinGet" / "Links"))
            elif variable == "USERPROFILE":
                candidate_dirs.append(str(Path(base) / ".local" / "bin"))
            else:
                candidate_dirs.append(str(Path(base) / "Python" / "Scripts"))
    else:
        candidate_dirs.append(str(Path.home() / ".local" / "bin"))
    candidate_dirs.append(str(Path(repo) / "tools" / "bin"))
    missing_from_user = [
        entry for entry in dedupe_paths([d for d in candidate_dirs if Path(d).exists()], windows)
        if entry not in user
    ]
    return {"stale_in_session": stale, "missing_from_user": missing_from_user}


def read_environment_path(scope):
    if os.name != "nt":
        return os.environ.get("PATH", "")
    import winreg

    root = winreg.HKEY_CURRENT_USER if scope == "user" else winreg.HKEY_LOCAL_MACHINE
    try:
        with winreg.OpenKey(root, "Environment") as key:
            value, _kind = winreg.QueryValueEx(key, "Path")
            return os.path.expandvars(value)
    except OSError:
        return ""


def append_user_path(directories, backup_root=None):
    """Append directories to the Windows user PATH, returning a backup path."""
    if os.name != "nt":
        raise OSError("automatic PATH updates are only implemented for Windows")
    if not directories:
        return None
    import winreg

    root = winreg.HKEY_CURRENT_USER
    with winreg.OpenKey(root, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
        try:
            current, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            current, kind = "", winreg.REG_EXPAND_SZ
        entries = dedupe_paths(path_entries(current) + list(directories))
        updated = os.pathsep.join(entries)
        backup = common.write_json(
            Path(backup_root or common.cache_root()) / f"path-backup-{common.utc_now().replace(':', '')}.json",
            {"scope": "user", "previous": current, "updated": updated},
        )
        winreg.SetValueEx(key, "Path", 0, kind, updated)
    os.environ["PATH"] = os.environ.get("PATH", "") + os.pathsep + os.pathsep.join(directories)
    return str(backup)


def collect_checks(repo=common.ROOT, runner=common.run_capture, which=None,
                   platform_name=None, ports=None, do_path_fix=False, do_eol_fix=False,
                   include_cache=True):
    repo = Path(repo)
    platform_name = platform_name or sys.platform
    windows = platform_name.startswith("win") or os.name == "nt"
    process_path = os.environ.get("PATH", "")
    user_path = read_environment_path("user")
    machine_path = read_environment_path("machine")
    search_path = os.pathsep.join(dedupe_paths(
        path_entries(process_path) + path_entries(user_path) + path_entries(machine_path)
        + [str(repo / "tools" / "bin")], windows,
    ))
    which = which or (lambda name: shutil.which(name, path=search_path))
    checks = []

    system = platform.system() or platform_name
    checks.append(Check("platform", "info",
                        f"{system} {platform.release()} {platform.machine()} · "
                        f"Python {platform.python_version()} · {os.cpu_count()} CPUs"))
    total_ram, available_ram = common.memory_bytes()
    checks.append(Check(
        "memory", "ok" if available_ram >= 4 * common.GIB else "warn",
        f"{common.human_bytes(total_ram)} total, {common.human_bytes(available_ram)} available",
        "" if available_ram >= 4 * common.GIB else "close idle containers/editors before heavy suites",
    ))
    free_disk = common.disk_free_bytes(repo)
    checks.append(Check(
        "disk", "ok" if free_disk >= 10 * common.GIB else "warn",
        f"{common.human_bytes(free_disk)} free at {repo.anchor or repo}",
        "" if free_disk >= 10 * common.GIB else "Docker images and sandboxes need >10 GiB",
    ))
    slots = common.default_slots(total_ram, os.cpu_count() or 1)
    checks.append(Check("test-slots", "info", f"{slots} heavy suite slot(s) by default",
                        "override with BAKATA_TEST_SLOTS"))

    git = runner(["git", "rev-parse", "--show-toplevel"], cwd=repo, timeout=20)
    if git["returncode"] == 0:
        branch = runner(["git", "branch", "--show-current"], cwd=repo, timeout=20)["stdout"] or "detached"
        remote = runner(["git", "remote", "get-url", "origin"], cwd=repo, timeout=20)["stdout"] or "no origin"
        dirty = runner(["git", "status", "--porcelain"], cwd=repo, timeout=30)["stdout"]
        checks.append(Check("git-checkout", "ok", f"{branch} @ {git['stdout']} · {remote}"))
        checks.append(Check("git-worktree", "ok" if not dirty else "info",
                            "clean" if not dirty else f"{len(dirty.splitlines())} pending path(s)"))
    else:
        checks.append(Check("git-checkout", "fail", git["stderr"] or "not a git checkout",
                            "run inside the repository"))
    autocrlf = runner(["git", "config", "--get", "core.autocrlf"], cwd=repo, timeout=20)["stdout"]
    crlf = common.tracked_crlf_files(repo)
    if do_eol_fix and crlf:
        fixed = common.normalize_crlf(repo)
        crlf = common.tracked_crlf_files(repo)
        checks.append(Check("line-endings", "ok", f"normalized {len(fixed)} working-tree file(s)"))
    checks.append(Check(
        "line-endings", "ok" if not crlf else "warn",
        ("LF working tree" if not crlf else f"{len(crlf)} tracked file(s) with CRLF in the working tree")
        + (f" · core.autocrlf={autocrlf}" if autocrlf else ""),
        "" if not crlf else "python scripts/dev_doctor.py --fix-eol (index content is not changed)",
    ))
    core_worktree = runner(["git", "config", "--get", "core.worktree"], cwd=repo, timeout=20)["stdout"]
    checks.append(core_worktree_check(core_worktree, platform_name))
    dotgit_text = ""
    if (repo / ".git").is_file():
        try:
            dotgit_text = (repo / ".git").read_text(encoding="utf-8", errors="replace")
        except OSError:
            dotgit_text = ""
    checks.append(dotgit_check(dotgit_text, platform_name))

    unpinned = unpinned_images(compose_files(repo))
    checks.append(Check(
        "image-pins", "ok" if not unpinned else "warn",
        f"{len(compose_files(repo))} compose file(s) use version/digest pins"
        if not unpinned else f"{len(unpinned)} unpinned image reference(s)",
        "" if not unpinned else "; ".join(
            f"{Path(item['file']).name}:{item['line']} {item['image']}" for item in unpinned[:3]
        ) + " -> pin a version or digest",
    ))

    for spec in TOOLS:
        if spec.name == "wsl" and not windows:
            continue
        checks.append(probe_tool(spec, which, runner))

    gh = runner(["gh", "auth", "status"], timeout=30) if which("gh") else None
    if gh is not None:
        checks.append(Check("gh-auth", "ok" if gh["returncode"] == 0 else "warn",
                            "authenticated" if gh["returncode"] == 0 else "not authenticated",
                            "" if gh["returncode"] == 0 else "gh auth login (needed by bci.py full)"))

    docker = runner(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=30) if which("docker") else None
    if docker is not None:
        reachable = docker["returncode"] == 0
        checks.append(Check("docker-daemon", "ok" if reachable else "fail",
                            docker["stdout"] if reachable else common.first_line(docker["stderr"], 120),
                            "" if reachable else "start Docker Desktop; never restart other agents' containers"))
        compose = runner(["docker", "compose", "version", "--short"], timeout=30)
        checks.append(Check("docker-compose", "ok" if compose["returncode"] == 0 else "warn",
                            compose["stdout"] or common.first_line(compose["stderr"], 120)))

    if windows and which("wsl"):
        distros = runner(["wsl", "-l", "-q"], timeout=30)
        names = [
            line.replace("\x00", "").strip()
            for line in distros["stdout"].splitlines()
            if line.replace("\x00", "").strip()
        ]
        checks.append(Check("wsl-distros", "ok" if distros["returncode"] == 0 else "warn",
                            ", ".join(names) if names else "no distributions",
                            "" if names else "wsl --install -d Ubuntu-24.04"))

    port_map = ports
    if port_map is None:
        port_map = {"default-store": (STORE_PORT,), **discovered_sandbox_ports()}
    for name, values in port_map.items():
        busy = [port for port in values if not common.port_free(port)]
        checks.append(Check(
            f"port:{name}", "warn" if busy else "ok",
            f"free {', '.join(map(str, values))}" if not busy else f"in use: {', '.join(map(str, busy))}",
            "" if not busy else "another agent/sandbox may own it; pick a different sandbox or wait",
        ))

    audit = path_audit(repo, process_path, user_path, windows)
    if audit["stale_in_session"]:
        hint = "refresh this shell: . ./scripts/dev_env.ps1 (PowerShell) or source scripts/dev_env.sh"
        if do_path_fix:
            hint = "refresh this shell: . ./scripts/dev_env.ps1 (PowerShell) or source scripts/dev_env.sh"
        checks.append(Check("path-session", "warn",
                            f"{len(audit['stale_in_session'])} user PATH entr(ies) missing from this session",
                            hint))
    else:
        checks.append(Check("path-session", "ok", "session PATH includes user PATH entries"))
    if audit["missing_from_user"]:
        backup = None
        if do_path_fix:
            backup = append_user_path(audit["missing_from_user"])
        checks.append(Check(
            "path-user", "ok" if do_path_fix else "warn",
            (f"appended {len(audit['missing_from_user'])} dir(s) to user PATH (backup: {backup})"
             if do_path_fix else f"{len(audit['missing_from_user'])} tool dir(s) missing from user PATH"),
            "" if do_path_fix else "python scripts/dev_doctor.py --fix-path",
        ))
    else:
        checks.append(Check("path-user", "ok", "toolkit directories are present in the user PATH"))

    if include_cache and dev_cache is not None:
        cache = dev_cache.stats()
        checks.append(Check("cache", "info",
                            f"{common.human_bytes(cache['total']['bytes'])} in {cache['total']['path']}",
                            "python scripts/dev_cache.py --shell powershell"))
    qa_playwright = repo / "qa" / "node_modules" / "playwright" / "package.json"
    checks.append(Check("playwright", "ok" if qa_playwright.exists() else "warn",
                        "qa dependencies installed" if qa_playwright.exists() else "qa/node_modules is absent",
                        "" if qa_playwright.exists() else "npm --prefix qa ci"))
    return checks


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    parser.add_argument("--strict", action="store_true", help="warnings also fail")
    parser.add_argument("--fix-path", action="store_true", help="append missing tool dirs to the user PATH")
    parser.add_argument("--fix-eol", action="store_true", help="normalize CRLF working-tree copies")
    parser.add_argument("--quiet", action="store_true", help="only print the summary")
    parser.add_argument("--report", type=Path, help="also write the JSON report to this path")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    try:
        checks = collect_checks(do_path_fix=args.fix_path, do_eol_fix=args.fix_eol)
    except OSError as exc:
        print(f"environment diagnosis failed: {exc}", file=sys.stderr)
        return 1
    summary = summarize(checks, strict=args.strict)
    payload = {
        "generated_at": common.utc_now(),
        "root": str(common.ROOT),
        "checks": [check.__dict__ for check in checks],
        "summary": summary,
    }
    if args.report:
        common.write_json(args.report, payload)
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    elif args.quiet:
        counts = summary["counts"]
        print(f"{counts.get('ok', 0)} ok, {counts.get('warn', 0)} warn, "
              f"{counts.get('fail', 0)} fail, {counts.get('info', 0)} info")
    else:
        print(render(checks, summary))
    return summary["exit_code"]


if __name__ == "__main__":
    sys.exit(main())

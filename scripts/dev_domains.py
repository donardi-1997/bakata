#!/usr/bin/env python3
"""Domain-scoped local suites, preflight and evidence for the Bakatá BCI.

These commands are advisory local accelerators. They never approve a change:
Full CI remains the authoritative gate.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import dev_common as common

DOMAINS = ("scripts", "php", "compose", "security", "docs", "qa")
LABEL = re.compile(r"[A-Za-z0-9._-]{1,40}")


def _capture(command, cwd=None, timeout=900):
    return common.run_capture(command, cwd=cwd or common.ROOT, timeout=timeout)


def _print_result(command, result):
    status = "ok" if result["returncode"] == 0 else f"FAIL ({result['returncode']})"
    print(f"[{status:<10}] {' '.join(str(part) for part in command)}")
    if result["returncode"] != 0:
        output = result["stderr"] or result["stdout"]
        for line in output.splitlines()[:12]:
            print("    " + line)


def _run_many(commands):
    failures = 0
    for command in commands:
        result = _capture(command)
        _print_result(command, result)
        if result["returncode"] != 0:
            failures += 1
    return 1 if failures else 0


def changed_paths(root=common.ROOT):
    root = Path(root)
    paths = set()
    bases = []
    result = _capture(["git", "merge-base", "origin/main", "HEAD"], cwd=root, timeout=30)
    if result["returncode"] == 0 and result["stdout"]:
        bases.append(result["stdout"].strip())
    for command in (
        ["git", "diff", "--no-renames", "--name-only", "-z", "HEAD", "--"],
        ["git", "diff", "--cached", "--no-renames", "--name-only", "-z", "HEAD", "--"],
        ["git", "ls-files", "--others", "--exclude-standard", "-z"],
    ):
        raw = _capture(command, cwd=root, timeout=60)
        if raw["returncode"] == 0:
            paths.update(item for item in raw["stdout"].split("\0") if item)
    for base in bases:
        raw = _capture(["git", "diff", "--no-renames", "--name-only", "-z", f"{base}...HEAD", "--"],
                       cwd=root, timeout=60)
        if raw["returncode"] == 0:
            paths.update(item for item in raw["stdout"].split("\0") if item)
    return sorted(paths)


def tracked_files(suffix, root=common.ROOT):
    result = _capture(["git", "ls-files", "-z", f"*{suffix}"], cwd=root, timeout=60)
    if result["returncode"] != 0:
        return []
    return [item for item in result["stdout"].split("\0") if item]


def scripts_domain():
    return _run_many([
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "test_bbr*.py", "-v"],
        [sys.executable, "scripts/bci_local_tests.py", "--pattern", "test_bci_*.py"],
        [sys.executable, "scripts/bci_local_tests.py", "--pattern", "test_dev_*.py"],
    ])


def php_domain(all_files=False, root=common.ROOT):
    paths = tracked_files(".php", root)
    if not all_files:
        changed = set(changed_paths(root))
        selected = [path for path in paths if path in changed]
        if selected:
            paths = selected
    if not paths:
        print("no PHP files to lint")
        return 0
    # This standalone harness declares cURL stubs and is contracted to run
    # without extensions, so a normal lint would collide with real cURL.
    no_extension_lint = {"services/commerce-proxy/test_transport_failure.php"}
    commands = [
        ["php", "-n", "-l", path] if path in no_extension_lint else ["php", "-l", path]
        for path in paths
    ]
    commands.append([sys.executable, "scripts/bci_local_tests.py", "--php-contracts"])
    return _run_many(commands)


def compose_domain(root=common.ROOT):
    root = Path(root)
    commands = [
        ["docker", "compose", "--env-file", ".env.example", "config", "--quiet"],
        ["docker", "compose", "-f", "services/intelligence/compose.yaml", "config", "--quiet"],
    ]
    for path in sorted((root / "services").rglob("compose*.yaml")) if (root / "services").exists() else []:
        command = ["docker", "compose", "-f", str(path), "config", "--quiet"]
        if command not in commands:
            commands.append(command)
    sandbox_root = common.sandbox_root()
    if sandbox_root.exists():
        for directory in sorted(sandbox_root.iterdir()):
            env_file = directory / ".env"
            if not env_file.exists():
                continue
            values = common.read_env_file(env_file)
            project = values.get("COMPOSE_PROJECT_NAME", "")
            commands.append([
                "docker", "compose", "--project-name", project,
                "--env-file", str(env_file),
                "-f", "compose.yaml", "-f", "compose.sandbox.yaml",
                "config", "--quiet",
            ])
    return _run_many(commands)


def security_domain(root=common.ROOT, strict=False):
    root = Path(root)
    failures = 0
    result = _capture([sys.executable, "scripts/bci_security.py"], cwd=root)
    _print_result([sys.executable, "scripts/bci_security.py"], result)
    failures += result["returncode"] != 0
    if common.which("actionlint"):
        result = _capture(["actionlint", "-no-color"], cwd=root)
        _print_result(["actionlint", "-no-color"], result)
        failures += result["returncode"] != 0
    if common.which("zizmor"):
        result = _capture(["zizmor", "--format", "plain", ".github/workflows"], cwd=root)
        output = (result["stdout"] + "\n" + result["stderr"]).splitlines()
        findings = [
            line.strip() for line in output
            if re.search(r"(?i)(error|warning)\[", line)
        ]
        status = "ok" if not findings else ("FAIL" if strict else "warn")
        print(f"[{status:<10}] zizmor: {len(findings)} finding line(s) "
              f"(advisory unless --strict)")
        for line in findings[:10]:
            print("    " + line)
        if strict and result["returncode"] != 0:
            failures += 1
    return 1 if failures else 0


def docs_domain(root=common.ROOT):
    root = Path(root)
    failures = 0
    if (root / "scripts/check_design_system.py").exists():
        result = _capture([sys.executable, "scripts/check_design_system.py"], cwd=root)
        _print_result([sys.executable, "scripts/check_design_system.py"], result)
        failures += result["returncode"] != 0
    invalid = []
    for relative in tracked_files(".json", root):
        path = root / relative
        try:
            json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            invalid.append((relative, str(exc)))
    print(f"[{'ok' if not invalid else 'FAIL':<10}] JSON parse: "
          f"{len(tracked_files('.json', root)) - len(invalid)} valid, {len(invalid)} invalid")
    for relative, reason in invalid[:10]:
        print(f"    {relative}: {reason}")
    return 1 if failures or invalid else 0


def qa_domain(root=common.ROOT):
    root = Path(root)
    scripts = sorted((root / "qa").glob("*.mjs"))
    commands = [["node", "--check", str(path)] for path in scripts]
    if (root / "qa/header-css-test.mjs").exists():
        commands.append(["node", "qa/header-css-test.mjs"])
    if not common.which("node"):
        print("node is not on PATH", file=sys.stderr)
        return 127
    return _run_many(commands)


def run_domain(name, all_files=False, root=common.ROOT, strict=False):
    if name == "scripts":
        return scripts_domain()
    if name == "php":
        return php_domain(all_files, root)
    if name == "compose":
        return compose_domain(root)
    if name == "security":
        return security_domain(root, strict)
    if name == "docs":
        return docs_domain(root)
    if name == "qa":
        return qa_domain(root)
    if name == "all":
        codes = {domain: run_domain(domain, all_files, root, strict) for domain in DOMAINS}
        print(json.dumps(codes, indent=2, sort_keys=True))
        return 1 if any(codes.values()) else 0
    raise ValueError("unknown domain: " + name)


def domains_for_paths(paths):
    """Pick the cheapest domain suites that cover the changed file types."""
    selected = set()
    for path in paths or ():
        if path.startswith("scripts/") or path.endswith(".py"):
            selected.add("scripts")
        if path.endswith(".php"):
            selected.add("php")
        if "compose" in path or path.endswith((".yaml", ".yml")):
            selected.add("compose")
        if path.startswith(".github/") or "security" in path:
            selected.add("security")
        if path.startswith("docs/") or path.endswith((".json", ".md")):
            selected.add("docs")
        if path.startswith("qa/") or path.endswith((".mjs", ".js")):
            selected.add("qa")
    return [domain for domain in DOMAINS if domain in selected] or ["scripts"]


def _git_summary(root=common.ROOT):
    def value(command):
        result = _capture(command, cwd=root, timeout=30)
        return result["stdout"] if result["returncode"] == 0 else None

    return {
        "sha": value(["git", "rev-parse", "HEAD"]),
        "branch": value(["git", "branch", "--show-current"]) or "detached",
        "dirty": bool(value(["git", "status", "--porcelain"])),
        "remote": value(["git", "remote", "get-url", "origin"]),
    }


def preflight(json_output=False, root=common.ROOT):
    import dev_cache
    import dev_doctor
    import dev_slot

    started = time.perf_counter()
    checks = dev_doctor.collect_checks(repo=root, include_cache=False)
    summary = dev_doctor.summarize(checks)
    cache = dev_cache.stats()
    slots = dev_slot.SlotManager().status()
    payload = {
        "generated_at": common.utc_now(),
        "seconds": None,
        "git": _git_summary(root),
        "doctor": {"checks": [check.__dict__ for check in checks], "summary": summary},
        "cache": {"root": cache["total"]["path"], "bytes": cache["total"]["bytes"]},
        "slots": slots,
    }
    payload["seconds"] = round(time.perf_counter() - started, 3)
    if json_output:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(dev_doctor.render(checks, summary))
        print(f"\nCache: {common.human_bytes(cache['total']['bytes'])} at {cache['total']['path']}")
        print(f"Slots: {slots['slots']} at {slots['root']}")
        print(f"Preflight: {payload['seconds']}s")
    return summary["exit_code"]


def collect_evidence(label="local", note=None, root=common.ROOT):
    import dev_cache
    import dev_doctor
    import dev_slot

    if not LABEL.fullmatch(label):
        raise ValueError("evidence label must match [A-Za-z0-9._-]{1,40}")
    checks = dev_doctor.collect_checks(repo=root, include_cache=False)
    payload = {
        "schema": "bakata.dev.evidence.v1",
        "generated_at": common.utc_now(),
        "label": label,
        "note": note,
        "git": _git_summary(root),
        "platform": {"system": sys.platform, "python": sys.version.split()[0],
                     "cpu_count": os.cpu_count()},
        "resources": {"memory": common.memory_bytes(), "disk_free": common.disk_free_bytes(root),
                      "slots_default": common.default_slots()},
        "doctor": {"checks": [check.__dict__ for check in checks],
                   "summary": dev_doctor.summarize(checks)},
        "cache": dev_cache.stats(),
        "slots": dev_slot.SlotManager().status(),
    }
    try:
        import dev_sandbox
        payload["sandboxes"] = dev_sandbox.list_sandboxes()
    except (ImportError, OSError, ValueError):
        payload["sandboxes"] = []
    path = common.evidence_root() / f"evidence-{common.utc_now().replace(':', '')}-{label}.json"
    common.write_json(path, payload)
    print(str(path))
    return path


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    domain_parser = subparsers.add_parser("domain")
    domain_parser.add_argument("name", choices=DOMAINS + ("all",))
    domain_parser.add_argument("--all-files", action="store_true")
    domain_parser.add_argument("--strict", action="store_true",
                               help="make advisory static analysis failures blocking")
    preflight_parser = subparsers.add_parser("preflight")
    preflight_parser.add_argument("--json", action="store_true")
    evidence_parser = subparsers.add_parser("evidence")
    evidence_parser.add_argument("--label", default="local")
    evidence_parser.add_argument("--note")
    args = parser.parse_args(argv)
    if args.command == "domain":
        return run_domain(args.name, args.all_files, strict=args.strict)
    if args.command == "preflight":
        return preflight(args.json)
    if args.command == "evidence":
        collect_evidence(args.label, args.note)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())

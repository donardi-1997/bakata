#!/usr/bin/env python3
"""Build a C1 host package inventory from exact Git blobs; offline only.

Not an installer. No activation, systemd operations or host policy changes.
The historical technical-window receipt and commercial runtime remain intact.
"""
import argparse
import ast
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess

ROOT = "/usr/local/lib/bakata"
SCRIPTS = (
    "bakata_prod_release_executor", "bakata_prod_runtime_adapter",
    "bakata_prod_boot", "bakata_prod_upstream", "bakata_candidate_runtime_layer",
    "bakata_release_mounts", "bpr_qa_artifact", "bpr_qa_rehearsal",
    "backup_status", "bakata_composite_runtime", "bakata_scheduler_runner",
    "bakata_c1_access_fence", "bakata_c1_boot_handoff", "bakata_c1_descriptor",
    "bakata_c1_fenced_release", "bakata_c1_host_containment",
    "bakata_c1_application_evidence", "bakata_c1_live_collector",
    "bakata_c1_backup_evidence", "bakata_c1_initial_entry",
    "bakata_c1_initial_activation", "bakata_c1_initial_backend",
    "bakata_c1_initial_executor", "bakata_c1_initial_profile",
    "bakata_c1_native_backend", "bakata_c1_release_callbacks",
    "bakata_c1_release_entry", "bakata_c1_runtime_profile",
    "bakata_c1_stopped_recovery", "bakata_c1_swap_executor",
    "bakata_c1_swap_journal", "bakata_c1_terminal_archive",
)
UNITS = (
    "bakata-prod-runtime.service", "bakata-wordpress-upstream-prepare.service",
    "bakata-wordpress-upstream.service", "bakata-wordpress-upstream.socket",
    "nginx.service.d/bakata-runtime.conf",
)
SCHEDULER = ("bakata-scheduler-runner.service", "bakata-scheduler-runner.timer")


def sources():
    result = {f"scripts/{name}.py": (f"{ROOT}/scripts/{name}.py", "0644")
              for name in SCRIPTS}
    result["infra/ops-control/release_executor.py"] = (ROOT + "/release_executor.py", "0644")
    result["infra/ops-control/bakata-prod-release.sh"] = (
        "/usr/local/sbin/bakata-prod-release", "0755")
    for name in ("__init__.py", "composite_runtime.py"):
        path = "services/intelligence/intelligence/" + name
        result[path] = (ROOT + "/" + path, "0644")
    for prefix, units in (("infra/nginx/systemd/", UNITS), ("infra/systemd/", SCHEDULER)):
        for name in units:
            result[prefix + name] = ("/etc/systemd/system/" + name, "0644")
    return result


def validate_layout(payload):
    expected = {target for target, _ in sources().values()}
    if set(payload) != expected:
        raise ValueError("host-package-inventory-mismatch")
    modules = {PurePosixPath(path).stem: path for path in payload
               if path.startswith(ROOT + "/scripts/") and path.endswith(".py")}
    for path, raw in payload.items():
        if not path.endswith(".py"):
            continue
        parsed = ast.parse(raw, filename=path)
        for node in ast.walk(parsed):
            names = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                     else [node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
            for name in names:
                if name.startswith(("bakata_", "bpr_")) and name not in modules:
                    raise ValueError("host-package-missing-import:" + name)
                if name == "intelligence.composite_runtime":
                    if ROOT + "/services/intelligence/intelligence/composite_runtime.py" not in payload:
                        raise ValueError("host-package-missing-composite-module")
    python_paths = set()
    for path, raw in payload.items():
        if not path.startswith("/etc/systemd/system/"):
            continue
        for line in raw.decode("utf-8").splitlines():
            if not line.startswith(("ExecStart=", "ExecStop=")):
                continue
            command = shlex.split(line.split("=", 1)[1])
            if command and command[0] == "/usr/bin/python3":
                if len(command) < 2 or command[1] not in payload:
                    raise ValueError("host-package-unit-target-missing")
                python_paths.add(command[1])
    required = {ROOT + "/scripts/" + name + ".py" for name in
                ("bakata_prod_boot", "bakata_prod_upstream", "bakata_scheduler_runner")}
    if python_paths != required:
        raise ValueError("host-package-unit-target-mismatch")


def build(repository, source):
    if not isinstance(source, str) or not re.fullmatch(r"[0-9a-f]{40}", source):
        raise ValueError("exact-source-required")
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repository), *args])
    if git("rev-parse", source + "^{commit}").decode().strip() != source:
        raise ValueError("source-not-commit")
    payload, rows = {}, []
    for path, (target, mode) in sorted(sources().items()):
        entry = git("ls-tree", source, "--", path).decode().strip().split("\t")
        if len(entry) != 2 or entry[1] != path or not entry[0].startswith(("100644 blob ", "100755 blob ")):
            raise ValueError("host-package-source-not-regular:" + path)
        raw = git("show", source + ":" + path)
        if not raw or len(raw) > 2 * 1024 * 1024 or target in payload:
            raise ValueError("host-package-source-invalid:" + path)
        payload[target] = raw
        rows.append(dict(source=path, destination=target, mode=mode,
                         bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest()))
    validate_layout(payload)
    return dict(schema="bakata-c1-host-package-candidate-v1", source_commit=source,
                files=rows, total_bytes=sum(row["bytes"] for row in rows),
                deployment_authorized=False, deployment_performed=False,
                activation_authorized=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--source", required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.repository, args.source), sort_keys=True))


if __name__ == "__main__":
    main()

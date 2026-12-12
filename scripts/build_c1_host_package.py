#!/usr/bin/env python3
"""Build a C1 host package inventory from exact Git blobs; offline only.

Not an installer. No activation, systemd operations or host policy changes.
The historical technical-window receipt and commercial runtime remain intact.
"""
import argparse
import ast
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
from types import MappingProxyType
import zipfile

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
    "bakata_c1_bridge_enrollment", "bakata_c1_bridge_evidence",
    "bakata_c1_bridge_maintenance", "bakata_c1_bridge_release",
    "bakata_c1_writer_containment",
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


class FrozenSource:
    """Exact reviewed source bytes supplied by the independent recovery bundle.

    The bundle's independently pinned digest is the trust anchor; this class
    is not a Git signature verifier or a write authorization.
    """
    def __init__(self, source, blobs):
        if not isinstance(source, str) or not re.fullmatch(r"[0-9a-f]{40}", source):
            raise ValueError("exact-source-required")
        self.source = source
        self.blobs = MappingProxyType(dict(blobs))


def read_source_blob(repository, source, path, *, modes=("100644", "100755")):
    if isinstance(repository, FrozenSource):
        if repository.source != source or path not in repository.blobs:
            raise ValueError("frozen-source-binding:" + path)
        mode, raw = repository.blobs[path]
    else:
        def git(*args):
            return subprocess.check_output(["git", "-C", str(repository), *args], timeout=15)
        entry = git("ls-tree", source, "--", path).decode().strip().split("\t")
        if len(entry) != 2 or entry[1] != path:
            raise ValueError("host-package-source-not-regular:" + path)
        parts = entry[0].split()
        if len(parts) != 3 or parts[1] != "blob":
            raise ValueError("host-package-source-not-regular:" + path)
        mode, raw = parts[0], git("show", source + ":" + path)
    if mode not in modes or not isinstance(raw, bytes) or not 0 < len(raw) <= 2 * 1024 * 1024:
        raise ValueError("host-package-source-invalid:" + path)
    return raw


def _build(repository, source):
    if not isinstance(source, str) or not re.fullmatch(r"[0-9a-f]{40}", source):
        raise ValueError("exact-source-required")
    if isinstance(repository, FrozenSource):
        if repository.source != source:
            raise ValueError("frozen-source-commit-drift")
    elif subprocess.check_output(["git", "-C", str(repository), "rev-parse",
                                  source + "^{commit}"], timeout=15).decode().strip() != source:
        raise ValueError("source-not-commit")
    payload, rows = {}, []
    for path, (target, mode) in sorted(sources().items()):
        raw = read_source_blob(repository, source, path)
        if target in payload:
            raise ValueError("host-package-source-invalid:" + path)
        payload[target] = raw
        rows.append(dict(source=path, destination=target, mode=mode,
                         bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest()))
    validate_layout(payload)
    manifest = dict(schema="bakata-c1-host-package-candidate-v1", source_commit=source,
                    files=rows, total_bytes=sum(row["bytes"] for row in rows),
                    deployment_authorized=False, deployment_performed=False,
                    activation_authorized=False)
    return manifest, payload


def build(repository, source):
    return _build(repository, source)[0]


def archive_bytes(repository, source):
    """Deterministic transport only: no extraction or installation."""
    manifest, payload = _build(repository, source)
    members = {"manifest.json": (json.dumps(manifest, sort_keys=True,
                separators=(",", ":")).encode() + b"\n", 0o644)}
    for row in manifest["files"]:
        path = "payload/" + row["destination"].lstrip("/")
        members[path] = (payload[row["destination"]], int(row["mode"], 8))
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, (raw, mode) in sorted(members.items()):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (0o100000 | mode) << 16
            archive.writestr(info, raw)
    return output.getvalue()


def verify_archive(repository, source, raw):
    """Verify exact deterministic bytes against independently pinned Git source.

    No member is extracted, executed or trusted to choose the source commit.
    """
    expected = archive_bytes(repository, source)
    if not isinstance(raw, bytes) or raw != expected:
        raise ValueError("host-package-archive-mismatch")
    return dict(schema="bakata-c1-host-package-archive-verification-v1",
                source_commit=source, bytes=len(raw),
                sha256=hashlib.sha256(raw).hexdigest(),
                deployment_authorized=False, deployment_performed=False,
                activation_authorized=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--source", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--archive", type=Path, help="Create a new local transport ZIP, never install")
    mode.add_argument("--verify-archive", type=Path, help="Compare ZIP to exact Git source without extraction")
    args = parser.parse_args()
    if args.archive is not None:
        raw = archive_bytes(args.repository, args.source)
        receipt = verify_archive(args.repository, args.source, raw)
        # Never overwrite an existing artifact or follow an existing file symlink.
        with args.archive.open("xb") as stream:
            stream.write(raw)
        print(json.dumps(receipt, sort_keys=True))
    elif args.verify_archive is not None:
        expected = archive_bytes(args.repository, args.source)
        with args.verify_archive.open("rb") as stream:
            raw = stream.read(len(expected) + 1)
        print(json.dumps(verify_archive(args.repository, args.source, raw), sort_keys=True))
    else:
        print(json.dumps(build(args.repository, args.source), sort_keys=True))


if __name__ == "__main__":
    main()

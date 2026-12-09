#!/usr/bin/env python3
"""Rehearse reviewed catalog-only or commercial replacement and rollback in a private temporary tree.
Never starts WordPress, mounts a live volume, deploys or contacts a provider.
"""
import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
# The existing builder has a hyphenated filename.
import importlib.util
spec = importlib.util.spec_from_file_location("harden_dropify", Path(__file__).with_name("harden-dropify.py"))
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)
build, SHA, ROOT = builder.build, builder.SHA, builder.ROOT

ORIGINAL_TREE = "900f3149c2e512ac52836f37bc369c8a2f424784c0faf4d7c404a818d4ba9f6e"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def path_ok(name):
    return all(part not in ("", ".", "..") and re.fullmatch(r"[A-Za-z0-9_.@-]+", part)
               for part in name.split("/"))


def archive_files(path):
    if path.stat().st_size > 1048576:
        raise ValueError("Archive too large")
    files = {}
    total = 0
    with zipfile.ZipFile(path) as archive:
        for item in archive.infolist():
            if not item.filename.startswith(ROOT):
                raise ValueError("Unexpected ZIP root")
            name = item.filename[len(ROOT):]
            mode = stat.S_IFMT(item.external_attr >> 16)
            if item.is_dir():
                if mode not in (0, stat.S_IFDIR) or (name and not path_ok(name.rstrip("/"))):
                    raise ValueError("Unexpected directory")
                continue
            if not path_ok(name) or name in files or mode not in (0, stat.S_IFREG):
                raise ValueError("Unsafe archive entry")
            total += item.file_size
            if item.file_size > 2097152 or total > 8388608 or len(files) >= 53:
                raise ValueError("Unexpected archive size")
            files[name] = archive.read(item)
    if len(files) != 53:
        raise ValueError("Unexpected file count")
    return files


def tree_digest(files):
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        digest.update(name.encode("ascii") + b"\0" + sha(data).encode("ascii") + b"\n")
    return digest.hexdigest()


def materialize(directory, files):
    directory.mkdir()
    for name, data in files.items():
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as handle:
            handle.write(data)


def verify(directory, expected):
    found = {}
    if not directory.is_dir() or directory.is_symlink():
        raise ValueError("Missing plugin directory")
    for entry in directory.rglob("*"):
        if entry.is_symlink():
            raise ValueError("Symlink in staged plugin")
        if entry.is_dir():
            continue
        name = entry.relative_to(directory).as_posix()
        if not entry.is_file() or name not in expected or entry.stat().st_size > 2097152:
            raise ValueError("Unexpected staged file")
        found[name] = entry.read_bytes()
    if found != expected:
        raise ValueError("Staged files differ")
    return tree_digest(found)


def transaction_rehearsal(old, new, interrupt=None, tamper=None):
    """Exercise recovery states in an owned temporary tree, never a host install."""
    with tempfile.TemporaryDirectory(prefix="bakata-dropify-transaction-") as temp:
        root = Path(temp)
        active, saved, staged = (root / n for n in ("active", "saved", "staged"))
        rejected = root / "rejected"
        materialize(active, old)
        materialize(staged, new)
        verify(active, old)
        verify(staged, new)

        def recover():
            # Validate every existing tree before changing any path.
            for path, expected in ((active, new if saved.exists() and active.exists() else old),
                                   (saved, old), (staged, new), (rejected, new)):
                if path.exists() or path.is_symlink():
                    verify(path, expected)
            if saved.exists():
                if active.exists():
                    if rejected.exists():
                        raise ValueError("Recovery target occupied")
                    active.rename(rejected)
                saved.rename(active)
            verify(active, old)

        try:
            if interrupt == "prepared":
                raise InterruptedError()
            active.rename(saved)
            if interrupt == "saved":
                raise InterruptedError()
            staged.rename(active)
            if interrupt == "installed":
                raise InterruptedError()
            verify(active, new)
            verify(saved, old)
        except InterruptedError:
            if tamper:
                tamper(root)
            recover()
            return "recovered"
        recover()
        return "rolled_back"


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _journal(root, state, old_sha, new_sha):
    raw = json.dumps({"state": state, "old": old_sha, "new": new_sha},
                     sort_keys=True).encode()
    path = root / "journal"
    pending = root / "journal.pending"
    with pending.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(pending, path)
    _sync_dir(root)


def _files(directory):
    result = {}
    for entry in directory.rglob("*"):
        if entry.is_symlink():
            raise ValueError("Symlink in reference")
        if entry.is_file():
            result[entry.relative_to(directory).as_posix()] = entry.read_bytes()
        elif not entry.is_dir():
            raise ValueError("Unexpected reference")
    return result


def _restart_worker(root, action):
    """Private subprocess for disposable test roots, not a production CLI."""
    root = Path(root)
    old, new = _files(root / "reference-old"), _files(root / "reference-new")
    record = json.loads((root / "journal").read_text())
    old_sha, new_sha = tree_digest(old), tree_digest(new)
    if record["old"] != old_sha or record["new"] != new_sha:
        raise ValueError("Reference drift")
    active, saved, staged = (root / n for n in ("active", "saved", "staged"))
    rejected = root / "rejected"
    if action in ("prepared", "saved", "installed"):
        verify(active, old)
        verify(staged, new)
        if action == "prepared":
            os._exit(80)
        _journal(root, "saving", old_sha, new_sha)
        active.rename(saved)
        _sync_dir(root)
        if action == "saved":
            os._exit(80)
        _journal(root, "installing", old_sha, new_sha)
        staged.rename(active)
        _sync_dir(root)
        os._exit(80)
    recovery_actions = ("recover", "recover-intent", "recover-rejected", "recover-restored")
    if action not in recovery_actions or record["state"] not in (
            "prepared", "saving", "installing", "recovering"):
        raise ValueError("Unexpected journal state")
    paths = (active, saved, staged, rejected)
    if any(p.is_symlink() for p in paths):
        raise ValueError("Symlink in recovery layout")
    layout = tuple(p.exists() for p in paths)
    allowed = {"prepared": {(True, False, True, False)},
               "saving": {(True, False, True, False), (False, True, True, False)},
               "installing": {(False, True, True, False), (True, True, False, False)},
               "recovering": {(True, False, True, False), (False, True, True, False),
                              (True, True, False, False), (False, True, False, True),
                              (True, False, False, True)}}
    if layout not in allowed[record["state"]]:
        raise ValueError("Unexpected recovery layout")
    if saved.exists():
        verify(saved, old)
    if staged.exists():
        verify(staged, new)
    if rejected.exists():
        verify(rejected, new)
    if active.exists():
        verify(active, new if saved.exists() else old)
    if record["state"] != "recovering":
        _journal(root, "recovering", old_sha, new_sha)
    if action == "recover-intent":
        os._exit(80)
    if saved.exists():
        if active.exists():
            active.rename(rejected)
            _sync_dir(root)
            if action == "recover-rejected":
                os._exit(80)
        saved.rename(active)
        _sync_dir(root)
        if action == "recover-restored":
            os._exit(80)
    verify(active, old)
    _journal(root, "restored", old_sha, new_sha)


def durable_restart_rehearsal(old, new, phase, recovery_interrupt=None):
    if os.name != "posix" or phase not in ("prepared", "saved", "installed"):
        raise ValueError("POSIX and a known interruption required")
    if recovery_interrupt not in (None, "recover-intent", "recover-rejected", "recover-restored"):
        raise ValueError("Unknown recovery interruption")
    if recovery_interrupt and phase != "installed":
        raise ValueError("Recovery interruption requires installed candidate")
    with tempfile.TemporaryDirectory(prefix="bakata-dropify-restart-") as temp:
        root = Path(temp)
        for name, files in (("reference-old", old), ("reference-new", new),
                            ("active", old), ("staged", new)):
            materialize(root / name, files)
            # Sync each regular file and all containing directories.
            for path in (root / name).rglob("*"):
                if path.is_file():
                    with path.open("rb") as stream:
                        os.fsync(stream.fileno())
            for path in sorted((p for p in (root / name).rglob("*") if p.is_dir()),
                               key=lambda p: len(p.parts), reverse=True):
                _sync_dir(path)
            _sync_dir(root / name)
        _sync_dir(root)
        _journal(root, "prepared", tree_digest(old), tree_digest(new))
        code = ("import importlib.util,sys,os; "
                "sys.path.insert(0,os.path.dirname(sys.argv[1])); "
                "s=importlib.util.spec_from_file_location('rehearsal',sys.argv[1]); "
                "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); "
                "m._restart_worker(sys.argv[2],sys.argv[3])")
        args = [sys.executable, "-c", code, str(Path(__file__).resolve()), str(root)]
        crash = subprocess.run(args + [phase], check=False)
        if crash.returncode != 80:
            raise ValueError("Expected simulated process crash")
        if recovery_interrupt:
            crash = subprocess.run(args + [recovery_interrupt], check=False)
            if crash.returncode != 80:
                raise ValueError("Expected simulated recovery crash")
        subprocess.run(args + ["recover"], check=True)
        if json.loads((root / "journal").read_text())["state"] != "restored":
            raise ValueError("Recovery receipt missing")
        verify(root / "active", old)
        return "recovered"


def rehearse(original, candidate, expected_sha, *, variant="catalog-only"):
    if variant not in ("catalog-only", "commercial"):
        raise ValueError("Unexpected rehearsal variant")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise ValueError("Explicit candidate SHA-256 required")
    if original.stat().st_size > 1048576 or sha(original.read_bytes()) != SHA:
        raise ValueError("Unexpected original ZIP")
    if candidate.stat().st_size > 1048576 or sha(candidate.read_bytes()) != expected_sha:
        raise ValueError("Unexpected candidate ZIP")
    old = archive_files(original)
    new = archive_files(candidate)
    if tree_digest(old) != ORIGINAL_TREE or old.keys() != new.keys() or old == new:
        raise ValueError("Unexpected source or candidate tree")
    for phase in ("prepared", "saved", "installed"):
        if transaction_rehearsal(old, new, phase) != "recovered":
            raise ValueError("Interrupted transaction did not recover")
    if transaction_rehearsal(old, new) != "rolled_back":
        raise ValueError("Transaction rollback failed")
    if variant == "commercial" and os.name == "posix":
        for phase in ("prepared", "saved", "installed"):
            durable_restart_rehearsal(old, new, phase)
        for phase in ("recover-intent", "recover-rejected", "recover-restored"):
            durable_restart_rehearsal(old, new, "installed", phase)
    with tempfile.TemporaryDirectory(prefix="bakata-dropify-rehearsal-") as temp:
        root = Path(temp)
        # Rebuild with the checked-out selected patch. Compare file bytes rather
        # than ZIP metadata so release tooling differences cannot mask a changed file.
        rebuilt = root / "rebuilt.zip"
        build(original, rebuilt, catalog_only=(variant == "catalog-only"))
        if archive_files(rebuilt) != new:
            raise ValueError("Candidate differs from selected build at this revision")
        plugins = root / "plugins"
        plugins.mkdir()
        active = plugins / "wc-dropi-integration"
        staged = root / "candidate"
        saved = root / "original"
        rejected = root / "rejected"
        materialize(active, old)
        materialize(staged, new)
        verify(active, old)
        verify(staged, new)

        # Rehearse a stopped application and same-filesystem directory renames.
        # Interruption after the first rename: only restore the verified saved tree.
        active.rename(saved)
        verify(saved, old)
        if active.exists():
            raise ValueError("Unexpected active path")
        saved.rename(active)
        verify(active, old)

        # Normal replacement, then explicit rollback.
        active.rename(saved)
        staged.rename(active)
        verify(active, new)
        verify(saved, old)
        active.rename(rejected)
        saved.rename(active)
        verify(active, old)
        verify(rejected, new)
        if list(plugins.iterdir()) != [active]:
            raise ValueError("More than one plugin in active directory")
        report = {"status":"passed", "original_zip_sha256":SHA,
                  "candidate_zip_sha256":expected_sha,
                  "original_tree_sha256":tree_digest(old),
                  "candidate_tree_sha256":tree_digest(new),
                  "files":len(old), "changed_files":sum(old[n]!=new[n] for n in old),
                  "interruption_recovered":True, "rollback_verified":True,
                  "live_installation_modified":False, "provider_queries":0}
    if variant == "commercial":
        report["variant"] = "commercial"
        report["commercial_activation_authorized"] = False
        report["durable_restart_rehearsal"] = os.name == "posix"
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--candidate-sha256", required=True)
    parser.add_argument("--variant", choices=("catalog-only", "commercial"), default="catalog-only")
    args = parser.parse_args()
    print(json.dumps(rehearse(args.original, args.candidate, args.candidate_sha256, variant=args.variant), sort_keys=True))

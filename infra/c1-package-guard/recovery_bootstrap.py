#!/usr/bin/env python3
"""Independent C1 recovery-bundle verifier and import probe.

Only a root-private, separately reviewed fixed bundle can be opened on host.
This bootstrap has no install/rollback/deploy CLI or writer-fence authority.
The reviewed bundle is loaded from verified bytes, not mutable host paths.
"""
import contextlib
import hashlib
import importlib
import importlib.abc
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import zipfile

ROOT = Path("/usr/local/lib/bakata-c1-recovery")
REVIEW = Path("/etc/bakata-commerce/recovery-bundle-review.json")
BUNDLE = ROOT / "recovery.zip"
SCHEMA = "bakata-c1-recovery-bundle-v1"
MAX_BUNDLE = 16 * 1024 * 1024
MAX_FILE = 2 * 1024 * 1024
MODULES = (
    "bakata_c1_native_maintenance", "bakata_c1_dispatch_admission",
    "bakata_c1_host_install_admission", "bakata_c1_host_install_transaction",
    "bakata_c1_package_boot_barrier", "bakata_c1_host_containment",
    "bakata_prod_release_executor", "bakata_prod_upstream",
    "bakata_c1_swap_journal", "build_c1_host_package",
    "bakata_candidate_runtime_layer", "bakata_release_mounts",
    "bpr_qa_artifact", "bpr_qa_rehearsal", "bakata_c1_local_writer_boundary",
    "bakata_c1_cold_recovery",
)
SOURCES = {name: "scripts/" + name + ".py" for name in MODULES}
SOURCES.update({
    "intelligence": "services/intelligence/intelligence/__init__.py",
    "intelligence.composite_runtime": "services/intelligence/intelligence/composite_runtime.py",
})
BOOTSTRAP_SOURCE = "infra/c1-package-guard/recovery_bootstrap.py"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "recovery-duplicate-json")
        result[key] = value
    return result


def parse(raw):
    return json.loads(raw, object_pairs_hook=unique)


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def hex_digest(value, length=64):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{" + str(length) + "}", value) is not None


def member(name):
    if name == "intelligence":
        return "modules/intelligence/__init__.py"
    return "modules/" + name.replace(".", "/") + ".py"


def validate_bundle(raw, *, source, digest, bootstrap_digest):
    require(isinstance(raw, bytes) and 0 < len(raw) <= MAX_BUNDLE
            and hex_digest(source, 40) and hex_digest(digest)
            and hex_digest(bootstrap_digest) and sha(raw) == digest,
            "recovery-bundle-binding")
    expected = {"manifest.json"} | {member(name) for name in SOURCES}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        infos = archive.infolist()
        require(len(infos) == len(expected) and {x.filename for x in infos} == expected
                and all(x.compress_type == zipfile.ZIP_STORED and not x.flag_bits & 1
                        and x.file_size <= MAX_FILE and x.compress_size == x.file_size
                        and x.create_system == 3 and x.external_attr >> 16 == 0o100644
                        for x in infos), "recovery-bundle-inventory")
        manifest = parse(archive.read("manifest.json"))
        require(type(manifest) is dict and set(manifest) == {
            "schema", "source_commit", "bootstrap_sha256", "modules"
        } and manifest["schema"] == SCHEMA and manifest["source_commit"] == source
            and manifest["bootstrap_sha256"] == bootstrap_digest
            and type(manifest["modules"]) is dict and set(manifest["modules"]) == set(SOURCES),
            "recovery-manifest-binding")
        payload = {}
        for name, path in SOURCES.items():
            data = archive.read(member(name))
            require(manifest["modules"][name] == {
                "source": path, "sha256": sha(data), "bytes": len(data)
            }, "recovery-module-drift:" + name)
            payload[name] = data
    return payload


class MemoryModules(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Load only the explicit reviewed modules, from already verified bytes."""
    def __init__(self, payload):
        require(set(payload) == set(SOURCES), "recovery-module-inventory")
        self.payload = dict(payload)

    def find_spec(self, fullname, path=None, target=None):
        if fullname not in self.payload:
            # Do not fall back to ambient versions of project modules.
            require(not fullname.startswith(("bakata_", "bpr_", "build_c1_", "intelligence")),
                    "recovery-unreviewed-import:" + fullname)
            return None
        return importlib.util.spec_from_loader(fullname, self,
                                               origin="recovery:" + member(fullname),
                                               is_package=fullname == "intelligence")

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        name = module.__name__
        module.__file__ = "recovery:" + member(name)
        exec(compile(self.payload[name], module.__file__, "exec"), module.__dict__)


@contextlib.contextmanager
def verified_modules(payload):
    require(not any(name in sys.modules for name in SOURCES), "recovery-ambient-module")
    finder = MemoryModules(payload)
    sys.meta_path.insert(0, finder)
    try:
        yield
    finally:
        sys.meta_path.remove(finder)
        for name in SOURCES:
            sys.modules.pop(name, None)


def probe(payload):
    with verified_modules(payload):
        native = importlib.import_module("bakata_c1_native_maintenance")
        engine = importlib.import_module("bakata_c1_host_install_transaction")
        dispatch = importlib.import_module("bakata_c1_dispatch_admission")
        cold = importlib.import_module("bakata_c1_cold_recovery")
        require(cold.native is native and callable(cold.observe) and callable(cold.execute),
                "recovery-cold-contract")
        require(issubclass(native.NativeTransaction, engine.FilesystemTransaction)
                and native.dispatch is dispatch and native.engine is engine
                and callable(native.execute), "recovery-native-contract")
        return {"state": "recovery-modules-verified",
                "modules": len(payload), "native_execution_performed": False,
                "installation_authorized": False, "activation_authorized": False,
                "deployment_authorized": False}


def trusted_directory(path):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 0
            and not info.st_mode & 0o022 and not os.listxattr(path, follow_symlinks=False),
            "recovery-directory-custody")


def read_private(path, limit, modes):
    for parent in reversed(path.parents):
        trusted_directory(parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_uid == before.st_gid == 0
                and before.st_nlink == 1 and stat.S_IMODE(before.st_mode) in modes
                and 0 < before.st_size <= limit and not os.listxattr(stream.fileno()),
                "recovery-file-custody")
        raw = stream.read(limit + 1)
        def identity(info):
            return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
                    info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        require(identity(before) == identity(os.fstat(stream.fileno())) == identity(path.lstat())
                and len(raw) == before.st_size, "recovery-file-drift")
    return raw


def main():
    # This is only a probe; provisioning and trust in the bootstrap itself
    # must be established independently. A receipt never authorizes writes.
    require(sys.argv[1:] == ["probe"] and os.geteuid() == os.getegid() == 0
            and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode,
            "recovery-probe-only")
    require(Path(__file__) == ROOT / "recovery_bootstrap.py",
            "recovery-fixed-bootstrap-path")
    raw_review = read_private(REVIEW, 32768, (0o400, 0o600))
    review = parse(raw_review)
    require(type(review) is dict and set(review) == {
        "schema", "source_commit", "bundle_sha256", "bootstrap_sha256", "review"
    } and review["schema"] == "bakata-c1-recovery-bundle-review-v1"
        and isinstance(review["review"], str) and bool(review["review"].strip()),
        "recovery-review")
    own = read_private(Path(__file__), MAX_FILE, (0o644,))
    require(sha(own) == review["bootstrap_sha256"], "recovery-bootstrap-drift")
    raw = read_private(BUNDLE, MAX_BUNDLE, (0o400, 0o600))
    payload = validate_bundle(raw, source=review["source_commit"],
                              digest=review["bundle_sha256"],
                              bootstrap_digest=review["bootstrap_sha256"])
    require(read_private(REVIEW, 32768, (0o400, 0o600)) == raw_review,
            "recovery-review-drift")
    result = probe(payload)
    print(json.dumps({**result, "source_commit": review["source_commit"],
                      "bundle_sha256": review["bundle_sha256"]}, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, ImportError, zipfile.BadZipFile) as exc:
        print("c1-recovery-probe-blocked:" + str(exc), file=sys.stderr)
        raise SystemExit(2)

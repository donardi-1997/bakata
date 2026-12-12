#!/usr/bin/env python3
"""Independent C1 recovery-bundle verifier and cold observation.

Only a root-private, separately reviewed fixed bundle can be opened on host.
Only explicit cold rollback actions with a distinct pinned request and a
kernel-frozen writer boundary are admitted, along with separately reviewed
warm inactive-package actions. No runtime activation or deployment.
The reviewed bundle is loaded from verified bytes, not mutable host paths.
"""
import contextlib
import datetime as dt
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
SCHEMA = "bakata-c1-recovery-bundle-v2"
COLD_REQUEST = Path("/etc/bakata-commerce/cold-observation-request.json")
COLD_WRITE_REQUEST = Path("/etc/bakata-commerce/cold-write-request.json")
COLD_WRITES = ("cold-rollback", "cold-release-rolled-back", "cold-restore-operations-lock")
WARM_WRITES = ("install", "rollback", "release-installed", "release-rolled-back")
WARM_REQUEST = Path("/etc/bakata-commerce/native-write-request.json")
WARM_AUTH = Path("/etc/bakata-commerce/native-action-review.json")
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
    "bakata_c1_cold_recovery", "bakata_c1_kernel_writer_fence",
)
SOURCES = {name: "scripts/" + name + ".py" for name in MODULES}
SOURCES.update({
    "intelligence": "services/intelligence/intelligence/__init__.py",
    "intelligence.composite_runtime": "services/intelligence/intelligence/composite_runtime.py",
})
BOOTSTRAP_SOURCE = "infra/c1-package-guard/recovery_bootstrap.py"
GUARD_UNITS = ("bakata-prod-runtime.service", "bakata-wordpress-upstream-prepare.service",
               "bakata-wordpress-upstream.service", "bakata-wordpress-upstream.socket",
               "bakata-scheduler-runner.service", "bakata-scheduler-runner.timer")
DISPATCH_UNITS = (GUARD_UNITS[0], GUARD_UNITS[1], GUARD_UNITS[4])
GUARD_SOURCES = {"infra/c1-package-guard/check.py", "infra/c1-package-guard/dispatch.py"} | {
    "infra/c1-package-guard/systemd/" + unit + ".d/90-c1-package-barrier.conf" for unit in GUARD_UNITS
} | {
    "infra/c1-package-guard/dispatcher-systemd/" + unit + ".d/91-c1-package-dispatch.conf" for unit in DISPATCH_UNITS
}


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


def validate_bundle(raw, *, source, digest, bootstrap_digest, with_sources=False):
    require(isinstance(raw, bytes) and 0 < len(raw) <= MAX_BUNDLE
            and hex_digest(source, 40) and hex_digest(digest)
            and hex_digest(bootstrap_digest) and sha(raw) == digest,
            "recovery-bundle-binding")
    expected = {"manifest.json"} | {member(name) for name in SOURCES}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        infos = archive.infolist()
        require(0 < len(infos) <= 128 and len({x.filename for x in infos}) == len(infos)
                and expected <= {x.filename for x in infos}
                and all(x.compress_type == zipfile.ZIP_STORED and not x.flag_bits & 1
                        and x.file_size <= MAX_FILE and x.compress_size == x.file_size
                        and x.create_system == 3 and x.external_attr >> 16 == 0o100644
                        for x in infos), "recovery-bundle-inventory")
        manifest = parse(archive.read("manifest.json"))
        require(type(manifest) is dict and set(manifest) == {
            "schema", "source_commit", "bootstrap_sha256", "modules", "source_files"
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
        rows = manifest["source_files"]
        require(type(rows) is dict and 0 < len(rows) <= 100
                and GUARD_SOURCES <= set(rows)
                and all(isinstance(p, str) and re.fullmatch(r"(?:scripts|services|infra)/[A-Za-z0-9_.\-/]+", p)
                        and all(part not in ("", ".", "..") for part in p.split("/")) for p in rows),
                "recovery-source-inventory")
        require({x.filename for x in infos} == expected | {"source/" + p for p in rows},
                "recovery-bundle-inventory")
        frozen = {}
        for path, row in rows.items():
            data = archive.read("source/" + path)
            require(type(row) is dict and set(row) == {"mode", "sha256", "bytes"}
                    and row["mode"] in ("100644", "100755")
                    and 0 < len(data) <= MAX_FILE and row["bytes"] == len(data)
                    and row["sha256"] == sha(data), "recovery-source-drift:" + path)
            frozen[path] = (row["mode"], data)
        for name, path in SOURCES.items():
            if path in frozen:
                require(frozen[path][1] == payload[name], "recovery-source-module-drift:" + path)
    return (payload, frozen) if with_sources else payload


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


def frozen_inputs(source, blobs):
    package = importlib.import_module("build_c1_host_package")
    dispatch = importlib.import_module("bakata_c1_dispatch_admission")
    require(set(dispatch.independent_sources()) == GUARD_SOURCES
            and set(blobs) == set(package.sources()) | GUARD_SOURCES,
            "recovery-frozen-source-inventory")
    repository = package.FrozenSource(source, blobs)
    archive = package.archive_bytes(repository, source)
    dispatch.pinned_independent(repository, source)
    return repository, archive


def probe(payload, *, source=None, blobs=None):
    with verified_modules(payload):
        native = importlib.import_module("bakata_c1_native_maintenance")
        engine = importlib.import_module("bakata_c1_host_install_transaction")
        dispatch = importlib.import_module("bakata_c1_dispatch_admission")
        cold = importlib.import_module("bakata_c1_cold_recovery")
        fence = importlib.import_module("bakata_c1_kernel_writer_fence")
        require(callable(fence.held), "recovery-writer-fence-contract")
        require(cold.native is native and callable(cold.observe) and callable(cold.execute),
                "recovery-cold-contract")
        require(issubclass(native.NativeTransaction, engine.FilesystemTransaction)
                and native.dispatch is dispatch and native.engine is engine
                and callable(native.execute), "recovery-native-contract")
        result = {"state": "recovery-modules-verified",
                "modules": len(payload), "native_execution_performed": False,
                "installation_authorized": False, "activation_authorized": False,
                "deployment_authorized": False}
        if blobs is not None:
            _, archive = frozen_inputs(source, blobs)
            result.update(frozen_sources=len(blobs), host_archive_sha256=sha(archive))
        return result


def observe_cold(payload, blobs, *, source, bundle_digest, request):
    """Fixed observation only, with no Git checkout or mutable code imports."""
    require(type(request) is dict and set(request) == {
        "schema", "source_commit", "bundle_sha256", "archive_sha256",
        "review_sha256", "boundary_sha256", "original_boot_id", "cold_review_sha256"
    } and request["schema"] == "bakata-c1-cold-observation-request-v1"
        and request["source_commit"] == source and request["bundle_sha256"] == bundle_digest
        and all(hex_digest(request[k]) for k in ("archive_sha256", "review_sha256",
                                                "boundary_sha256", "cold_review_sha256")),
        "recovery-cold-request-binding")
    with verified_modules(payload):
        repository, archive = frozen_inputs(source, blobs)
        require(sha(archive) == request["archive_sha256"], "recovery-host-archive-drift")
        cold = importlib.import_module("bakata_c1_cold_recovery")
        return cold.observe(repository=repository, source=source, archive=archive,
                            digest=request["archive_sha256"], review_sha256=request["review_sha256"],
                            boundary_sha256=request["boundary_sha256"],
                            original_boot_id=request["original_boot_id"],
                            cold_review_sha256=request["cold_review_sha256"])


def execute_cold(payload, blobs, *, source, bundle_digest, action, request, verify_request):
    """Only the fixed reviewed kernel fence may supply native write admission."""
    require(action in COLD_WRITES and callable(verify_request)
            and type(request) is dict and set(request) == {
        "schema", "source_commit", "bundle_sha256", "archive_sha256",
        "review_sha256", "boundary_sha256", "original_boot_id", "cold_review_sha256",
        "action", "writer_fence_sha256"
    } and request["schema"] == "bakata-c1-cold-write-request-v1"
        and request["action"] == action and request["source_commit"] == source
        and request["bundle_sha256"] == bundle_digest
        and all(hex_digest(request[k]) for k in ("archive_sha256", "review_sha256",
                                                "boundary_sha256", "cold_review_sha256",
                                                "writer_fence_sha256")),
        "recovery-cold-write-request-binding")
    verify_request()
    with verified_modules(payload):
        repository, archive = frozen_inputs(source, blobs)
        require(sha(archive) == request["archive_sha256"], "recovery-host-archive-drift")
        cold = importlib.import_module("bakata_c1_cold_recovery")
        kernel = importlib.import_module("bakata_c1_kernel_writer_fence")

        @contextlib.contextmanager
        def fence():
            with kernel.held(source=source, archive_sha256=request["archive_sha256"],
                             action=action, action_review_sha256=request["cold_review_sha256"],
                             policy_sha256=request["writer_fence_sha256"]) as verify:
                def check():
                    verify_request()
                    verify()
                    verify_request()
                check()
                yield check

        return cold.execute(action=action[len("cold-"):], repository=repository,
                            source=source, archive=archive, digest=request["archive_sha256"],
                            review_sha256=request["review_sha256"],
                            boundary_sha256=request["boundary_sha256"],
                            original_boot_id=request["original_boot_id"],
                            cold_review_sha256=request["cold_review_sha256"],
                            writer_fence=fence)


def execute_warm(payload, blobs, *, source, bundle_digest, action, request, verify_request):
    """A fixed warm action with its own fresh review, separate from the journal."""
    require(action in WARM_WRITES and callable(verify_request)
            and type(request) is dict and set(request) == {
        "schema", "source_commit", "bundle_sha256", "archive_sha256",
        "review_sha256", "boundary_sha256", "original_boot_id",
        "action", "action_review_sha256", "writer_fence_sha256"
    } and request["schema"] == "bakata-c1-native-write-request-v1"
        and request["action"] == action and request["source_commit"] == source
        and request["bundle_sha256"] == bundle_digest
        and all(hex_digest(request[k]) for k in ("archive_sha256", "review_sha256",
                                                "boundary_sha256", "action_review_sha256",
                                                "writer_fence_sha256")),
        "recovery-native-write-request-binding")
    verify_request()
    with verified_modules(payload):
        repository, archive = frozen_inputs(source, blobs)
        require(sha(archive) == request["archive_sha256"], "recovery-host-archive-drift")
        native = importlib.import_module("bakata_c1_native_maintenance")
        kernel = importlib.import_module("bakata_c1_kernel_writer_fence")
        machine = native.admission.require_identity()
        raw = read_private(WARM_AUTH, 32768, (0o400, 0o600))
        require(sha(raw) == request["action_review_sha256"], "recovery-native-action-review-digest")
        review = parse(raw)

        def check_review():
            verify_request()
            require(read_private(WARM_AUTH, 32768, (0o400, 0o600)) == raw
                    and native.admission.require_identity() == machine
                    and native.boundary.boot_id() == request["original_boot_id"],
                    "recovery-native-action-review-drift")
            require(type(review) is dict and set(review) == {
                "schema", "machine_sha256", "source_commit", "archive_sha256",
                "review_sha256", "boundary_sha256", "boot_id", "action",
                "issued_at", "expires_at", "review"
            } and review["schema"] == "bakata-c1-native-action-review-v1"
                and review["machine_sha256"] == machine
                and review["boot_id"] == request["original_boot_id"]
                and all(review[k] == request[k] for k in ("source_commit", "archive_sha256",
                                                         "review_sha256", "boundary_sha256", "action"))
                and isinstance(review["review"], str) and bool(review["review"].strip()),
                "recovery-native-action-review-binding")
            try:
                issued = dt.datetime.fromisoformat(review["issued_at"])
                expires = dt.datetime.fromisoformat(review["expires_at"])
                now = dt.datetime.now(dt.timezone.utc)
                valid = (issued.utcoffset() == expires.utcoffset() == dt.timedelta(0)
                         and issued <= now < expires
                         and dt.timedelta(0) < expires - issued <= dt.timedelta(hours=24))
            except (TypeError, ValueError, OverflowError):
                valid = False
            require(valid, "recovery-native-action-review-time")

        check_review()

        @contextlib.contextmanager
        def fence():
            with kernel.held(source=source, archive_sha256=request["archive_sha256"],
                             action=action, action_review_sha256=request["action_review_sha256"],
                             policy_sha256=request["writer_fence_sha256"]) as verify:
                def check():
                    check_review()
                    verify()
                    check_review()
                check()
                yield check

        return native.execute(action=action, repository=repository, source=source,
                              archive=archive, digest=request["archive_sha256"],
                              review_sha256=request["review_sha256"],
                              boundary_sha256=request["boundary_sha256"],
                              original_boot_id=request["original_boot_id"],
                              writer_fence=fence)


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
    # Provisioning and trust in the bootstrap itself must be established
    # independently. No generic action, path or fence callback from argv.
    require(len(sys.argv) == 2 and sys.argv[1] in ("probe", "cold-observe", *COLD_WRITES, *WARM_WRITES)
            and os.geteuid() == os.getegid() == 0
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
    payload, blobs = validate_bundle(raw, source=review["source_commit"],
                                     digest=review["bundle_sha256"],
                                     bootstrap_digest=review["bootstrap_sha256"], with_sources=True)
    require(read_private(REVIEW, 32768, (0o400, 0o600)) == raw_review,
            "recovery-review-drift")
    if sys.argv[1:] == ["probe"]:
        result = probe(payload, source=review["source_commit"], blobs=blobs)
    elif sys.argv[1:] == ["cold-observe"]:
        request = read_private(COLD_REQUEST, 32768, (0o400, 0o600))
        result = observe_cold(payload, blobs, source=review["source_commit"],
                              bundle_digest=review["bundle_sha256"], request=parse(request))
        require(read_private(COLD_REQUEST, 32768, (0o400, 0o600)) == request
                and read_private(REVIEW, 32768, (0o400, 0o600)) == raw_review,
                "recovery-cold-request-drift")
    else:
        cold = sys.argv[1] in COLD_WRITES
        request_path = COLD_WRITE_REQUEST if cold else WARM_REQUEST
        request = read_private(request_path, 32768, (0o400, 0o600))
        def verify_request():
            require(read_private(request_path, 32768, (0o400, 0o600)) == request
                    and read_private(REVIEW, 32768, (0o400, 0o600)) == raw_review
                    and sha(read_private(BUNDLE, MAX_BUNDLE, (0o400, 0o600))) == review["bundle_sha256"]
                    and sha(read_private(Path(__file__), MAX_FILE, (0o644,))) == review["bootstrap_sha256"],
                    "recovery-cold-write-request-drift")
        execute = execute_cold if cold else execute_warm
        result = execute(payload, blobs, source=review["source_commit"],
                              bundle_digest=review["bundle_sha256"], action=sys.argv[1],
                              request=parse(request), verify_request=verify_request)
    print(json.dumps({**result, "source_commit": review["source_commit"],
                      "bundle_sha256": review["bundle_sha256"]}, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, ImportError, zipfile.BadZipFile) as exc:
        print("c1-recovery-probe-blocked:" + str(exc), file=sys.stderr)
        raise SystemExit(2)

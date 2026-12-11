"""Installed, unmodified entrypoint rejection proof in a private mount namespace.

This is deliberately NOT a successful installed-wrapper/Docker integration proof:
the adapter's defaults name PROD resources. No alternate adapter, patched defaults
or callbacks are supplied.
Requires root WSL/Linux, unshare, and explicit opt-in. Never mounts shared paths
outside the new namespace; masks /run so Docker cannot access a host socket.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

from dev_slot import SlotManager

ROOT = Path(__file__).resolve().parents[1]
OPT_IN = os.name == "posix" and os.getenv("BAKATA_INSTALLED_ENTRYPOINT_TEST") == "1"


def namespace_probe(parent_namespace):
    actual_parent = os.readlink(f"/proc/{os.getppid()}/ns/mnt")
    own_namespace = os.readlink("/proc/self/ns/mnt")
    if (os.geteuid() != 0 or actual_parent != parent_namespace
            or own_namespace == actual_parent
            or own_namespace == os.readlink("/proc/1/ns/mnt")):
        raise RuntimeError("private-root-mount-namespace-required")
    # unshare --propagation private is mandatory; also reject any shared mount.
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        if any(field.startswith("shared:") for field in line.split(" - ")[0].split()[6:]):
            raise RuntimeError("mount-propagation-not-private")
    for target in ("/usr/local", "/etc", "/srv", "/var/lib", "/var/backups", "/run"):
        subprocess.run(["mount", "-t", "tmpfs", "-o", "mode=0755,nosuid,nodev",
                        "bakata-installed-proof", target], check=True, capture_output=True)
    package = json.loads((ROOT / "infra/ops-control/control-runtime-package-v1.json").read_text())
    installed = []
    for row in package["files"]:
        destination = Path(row["destination"])
        if (not destination.is_relative_to("/usr/local/lib/bakata")
                and destination != Path("/usr/local/sbin/bakata-prod-release")):
            raise RuntimeError("unexpected-package-destination")
        source = ROOT / row["source"]
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        destination.chmod(int(row["mode"], 8))
        digest = hashlib.sha256(destination.read_bytes()).hexdigest()
        if digest != hashlib.sha256(source.read_bytes()).hexdigest():
            raise RuntimeError("installed-bytes-mismatch")
        installed.append({"source": row["source"], "sha256": digest,
                          "matches_package_pin": digest == row["sha256"]})

    # Construct root-owned immutable synthetic release through the existing helper.
    from test_bci_runtime_manifest import build_release
    from bakata_prod_release_executor import _point
    releases = Path("/srv/bakata/releases")
    releases.mkdir(parents=True)
    release = build_release(releases)
    _point(Path("/srv/bakata/current"), release)
    policy_path = Path("/etc/bakata/migration-policy.json")
    policy_path.parent.mkdir(mode=0o700)
    digest = hashlib.sha256((release / "runtime-manifest.json").read_bytes()).hexdigest()
    valid = {"schema": "bakata-migration-policy-v1", "release_digest": digest,
             "policy": "no-data-change", "evidence": "synthetic sandbox only"}
    wrapper = "/usr/local/sbin/bakata-prod-release"

    def invoke(sha="a" * 40, correlation="c" * 64):
        process = subprocess.run(
            [wrapper, sha, correlation], capture_output=True, text=True, timeout=30,
            env={"PATH": "/usr/bin:/bin", "HOME": "/root", "LC_ALL": "C.UTF-8"})
        if sha == "not-a-sha" or correlation == "not-a-correlation":
            if process.returncode != 1 or process.stdout.strip():
                raise AssertionError("wrapper-invalid-arguments-not-rejected")
            return "wrapper-invalid-arguments"
        if process.returncode != 2:
            raise AssertionError("installed-entrypoint-did-not-block")
        return json.loads(process.stdout)["reason"]

    reasons = {}
    reasons["invalid_sha"] = invoke(sha="not-a-sha")
    reasons["invalid_correlation"] = invoke(correlation="not-a-correlation")
    reasons["missing_policy"] = invoke()
    for name, changes, mode in (
            ("wrong_digest", {"release_digest": "0" * 64}, 0o600),
            ("unknown_policy", {"policy": "unknown"}, 0o600),
            ("empty_evidence", {"evidence": ""}, 0o600),
            ("world_readable_policy", {}, 0o644)):
        policy_path.write_text(json.dumps({**valid, **changes}))
        policy_path.chmod(mode)
        reasons[name] = invoke()
    policy_path.chmod(0o600)
    policy_path.write_text(json.dumps(valid))
    reasons["valid_policy_no_backup"] = invoke()
    # Same invocation must remain a non-mutating rejection.
    reasons["repeat_valid_policy_no_backup"] = invoke()
    assert reasons["invalid_sha"] == "wrapper-invalid-arguments", reasons
    assert reasons["invalid_correlation"] == "wrapper-invalid-arguments", reasons
    for key in ("missing_policy", "wrong_digest", "unknown_policy", "empty_evidence",
                "world_readable_policy"):
        assert reasons[key] == "migration-policy-unverified", reasons
    assert reasons["valid_policy_no_backup"] == "no-backup", reasons
    assert reasons["repeat_valid_policy_no_backup"] == "no-backup", reasons
    assert not Path("/etc/bakata/runtime-consumes-current").exists()
    assert not Path("/var/lib/bakata/production/release-journal.json").exists()
    assert not Path("/run/docker.sock").exists()
    assert Path(wrapper).stat().st_mode & 0o777 == 0o755
    assert Path("/srv/bakata/current").resolve() == release
    print(json.dumps({
        "proof": "installed-unmodified-entrypoint-rejections",
        "callbacks_injected": False, "private_mount_namespace": True,
        "host_docker_socket_masked": True, "reasons": reasons,
        "installed_sources": installed,
        "installed_wrapper_available": True,
        "full_installed_docker_integration": "blocked-fixed-prod-defaults-and-desktop-binds",
        "production_or_test_access": False,
    }, sort_keys=True))


@unittest.skipUnless(OPT_IN, "opt-in root private-namespace installed entrypoint proof")
class InstalledEntrypointSandbox(unittest.TestCase):
    def test_installed_entrypoint_real_subprocess_rejects_invalid_authorization(self):
        manager = SlotManager(owner="installed-entrypoint-sandbox")
        manager.acquire(timeout=120, command=Path(__file__).name)
        try:
            child = subprocess.run(
                ["unshare", "-m", "--propagation", "private", "/usr/bin/python3",
                 str(Path(__file__).resolve()), "--namespace-probe",
                 os.readlink("/proc/self/ns/mnt")],
                capture_output=True, text=True, timeout=120)
            self.assertEqual(child.returncode, 0, child.stderr)
            evidence = json.loads(child.stdout)
            self.assertFalse(evidence["callbacks_injected"])
            print(json.dumps(evidence, sort_keys=True))
        finally:
            print(json.dumps({"heavy_slot_released": manager.release()}))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--namespace-probe" and OPT_IN:
        namespace_probe(sys.argv[2])
    else:
        unittest.main(verbosity=2)

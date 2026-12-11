"""C1-aware immutable WordPress profile and native runtime verification.

No CLI, activation or release wiring. A reviewed backend must independently
verify named network IDs, both journals, actual image ID, custody and lock
before using these primitives. This is not a second deployment system.
"""
import contextlib
import copy
import os
import subprocess
from pathlib import Path

import bakata_prod_runtime_adapter as base
import bakata_prod_upstream as up
import bakata_c1_swap_journal as ledger


class CommerceRuntime(base.RuntimeAdapter):
    def __init__(self, record, *, releases=base.RELEASES, current=base.CURRENT,
                 state=Path("/run/bakata-c1-runtime-adapter"), docker=base.DOCKER):
        ledger.validate(record)
        super().__init__(releases=releases, current=current, state=state, docker=docker)
        self.record = copy.deepcopy(record)
        self.next = self.container + "-c1-next"
        self.previous = self.container + "-c1-previous"

    def _validate(self, info, release):
        """Exact C1 profile, including stopped transition and runtime identities."""
        r = self.record
        old = r["old_policy"]["wordpress_id"]
        new = r["candidate_id"]
        identity = info.get("Id")
        base._require(identity == old or (new is not None and identity == new),
                      "c1-foreign-runtime-identity")
        candidate = identity == new
        expected = self.releases / r["new_release" if candidate else "old_release"]
        base._require(str(release) == str(expected), "c1-runtime-release-drift")
        host, config = info.get("HostConfig") or {}, info.get("Config") or {}
        base._require((host.get("RestartPolicy") or {}).get("Name") == "no"
                      and not host.get("DeviceRequests") and not host.get("PidMode")
                      and not (host.get("IpcMode") or "").startswith("host")
                      and not host.get("PublishAllPorts"), "c1-runtime-host-access-drift")
        labels = config.get("Labels") or {}
        if candidate:
            base._require(labels.get("bakata.c1.transaction") == r["transaction"],
                          "c1-runtime-transaction-label-drift")
        running = (info.get("State") or {}).get("Running")
        base._require(type(running) is bool, "c1-runtime-state-unverified")
        mounts = info.get("Mounts") or []
        client = [m for m in mounts if m.get("Destination") == up.C1_CLIENT_TARGET]
        base._require(len(client) == 1 and client[0].get("Type") == "bind"
                      and client[0].get("Source") == up.C1_CLIENT_SOURCE
                      and client[0].get("RW") is False, "c1-runtime-client-mount-drift")
        nets = (info.get("NetworkSettings") or {}).get("Networks") or {}
        base._require(set(nets) <= {up.NETWORK, up.C1_APP}, "c1-runtime-extra-network")
        if running:
            base._require(set(nets) == {up.NETWORK, up.C1_APP}
                          and info.get("Name") == "/" + self.container,
                          "c1-running-runtime-topology-drift")
        for name, nid, address in (
                (up.NETWORK, r["base_network_id"], r["base_ip"]),
                (up.C1_APP, r["old_policy"]["app_network_id"], "172.30.246.3")):
            if name not in nets:
                continue
            binding = nets[name]
            base._require(binding.get("NetworkID") == nid or
                          (not running and binding.get("NetworkID") == ""),
                          "c1-runtime-network-id-drift")
            configured = (binding.get("IPAMConfig") or {}).get("IPv4Address")
            # Refuse a dynamic base endpoint before any active-C1 release.
            # Initial stage-2 activation must establish both static endpoints.
            base._require(configured == address, "c1-runtime-static-address-drift")
            base._require(not binding.get("GlobalIPv6Address"), "c1-runtime-ipv6-drift")
            if running:
                base._require(binding.get("IPAddress") == address, "c1-runtime-live-address-drift")
        # Reuse all pre-existing runtime invariants without weakening their
        # single-network default. The copied row excludes only reviewed C1.
        standard = dict(info, Mounts=[m for m in mounts if m.get("Destination") != up.C1_CLIENT_TARGET],
                        NetworkSettings=dict(info.get("NetworkSettings") or {},
                                             Networks={k: v for k, v in nets.items() if k != up.C1_APP}))
        return super()._validate(standard, expected)

    @contextlib.contextmanager
    def _environment_file(self, config):
        # Linux anonymous memory file. No persistent pathname or credential
        # cleanup transaction even if the writer dies before its finally block.
        base._require(hasattr(os, "memfd_create"), "c1-anonymous-env-required")
        fd = os.memfd_create("bakata-c1-env", os.MFD_CLOEXEC)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(os.dup(fd), "wb") as stream:
                stream.write(("\n".join(config["Env"]) + "\n").encode())
                stream.flush()
            os.lseek(fd, 0, os.SEEK_SET)
            self._env_fd = fd
            yield Path("/proc/self/fd") / str(fd)
        finally:
            self._env_fd = None
            os.close(fd)

    def run(self, *args, input=None, timeout=120):
        fd = getattr(self, "_env_fd", None)
        if fd is None:
            return super().run(*args, input=input, timeout=timeout)
        base._require(args[0] == "create" and "--env-file" in args
                      and args[args.index("--env-file")+1] == str(Path("/proc/self/fd")/str(fd)),
                      "c1-anonymous-env-operation-refused")
        process = subprocess.run([self.docker, *args], input=input,
                                 capture_output=True, timeout=timeout, pass_fds=(fd,))
        if process.returncode:
            raise base.RuntimeAdapterError("docker-operation-failed")
        return process.stdout

    def _creation_labels(self, config):
        labels = super()._creation_labels(config)
        labels["bakata.c1.transaction"] = self.record["transaction"]
        return labels

    def _extra_create_args(self, template, release):
        return ["--mount", f"type=bind,source={up.C1_CLIENT_SOURCE},target={up.C1_CLIENT_TARGET},readonly"]

    def create_candidate(self, captured_original, release):
        """Create stopped via the existing immutable template builder.

        Capture original before detaching to preserve aliases and environment.
        This must be called only after the prepared journal has been fsynced.
        No credentials are printed or written to named files.
        """
        r = self.record
        base._require(r["phase"] == "prepared" and r["candidate_id"] is None,
                      "c1-create-phase-drift")
        base._require(str(release) == str(self.releases / r["new_release"]),
                      "c1-create-target-drift")
        base._require((captured_original.get("State") or {}).get("Running") is True
                      and captured_original.get("Name") == "/" + self.container,
                      "c1-template-not-captured-live")
        # env-file records are line-oriented, so reject ambiguous encodings.
        env = (captured_original.get("Config") or {}).get("Env") or []
        base._require(all(isinstance(item, str) and "\n" not in item and "\r" not in item
                          and "\x00" not in item and "=" in item for item in env),
                      "c1-template-environment-format")
        names = [item.split("=", 1)[0] for item in env]
        base._require(len(set(names)) == len(names), "c1-template-duplicate-environment")
        value = super().create(self.next, captured_original, Path(release), address=r["base_ip"])
        try:
            identity = value.decode("ascii").strip()
        except (AttributeError, UnicodeError):
            raise base.RuntimeAdapterError("c1-create-identity-unverified") from None
        base._require(ledger.is_id(identity) and identity != r["old_policy"]["wordpress_id"],
                      "c1-create-identity-unverified")
        return identity

    def verify_runtime(self, identity, release):
        """Use native PHP inventory, Apache response and MariaDB SELECT 1."""
        base._require(ledger.is_id(identity), "c1-verify-identity-invalid")
        actual = super().verify(identity, Path(release))
        base._require(actual == identity, "c1-verify-identity-drift")
        # Readability only; never read or print credential content.
        check = self.run("exec", "--user", "33:33", identity, "/bin/sh", "-c",
                         "test -r /run/bakata-commerce-client/config.json && "
                         "test -r /run/bakata-commerce-client/proxy-ca.pem && "
                         "test ! -w /run/bakata-commerce-client/config.json", timeout=10)
        base._require(check == b"", "c1-client-permission-probe-unexpected-output")
        return actual

    def apply(self, release):
        raise base.RuntimeAdapterError("c1-runtime-not-wired-to-release-executor")

#!/usr/bin/env python3
"""Recreate the pinned WordPress consumer from /srv/bakata/current.

This is the `runtime_apply` extension of the existing release executor, not a
second release system. It preserves the verified container template (environment
through a private 0600 file, volume, network aliases, image, limits, labels and
entrypoint), mounts code read-only from the resolved release, and verifies the
effective tree, web server and database before declaring success.

Failures restore the previous canonical container and verify it. An
unverifiable restoration raises, leaving the executor's durable latch in
`reconciliation-required`. It never restores a database or touches TEST.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile

import bakata_prod_upstream as upstream

WP_IMAGE = upstream.WP_IMAGE
RELEASES = upstream.RELEASES
CURRENT = upstream.CURRENT
CONTAINER = upstream.WP
VOLUME = "bakata-recovery-wp-data-v3-20261208"
NETWORK = upstream.NETWORK
STATE = Path("/run/bakata-prod-runtime-adapter")
DOCKER = "/usr/bin/docker"
MOUNT_ROOT = "/var/www/html"
CODE_MOUNTS = (*upstream.CODE_MOUNTS, *upstream.OPTIONAL_MOUNTS)
MAX_ENV = 1024 * 1024


class RuntimeAdapterError(RuntimeError):
    """Sanitized failure; callers latch reconciliation, never print secrets."""


def _require(ok, reason):
    if not ok:
        raise RuntimeAdapterError(reason)


class RuntimeAdapter:
    def __init__(self, *, container=CONTAINER, volume=VOLUME, network=NETWORK,
                 image=WP_IMAGE, releases=RELEASES, current=CURRENT, state=STATE,
                 docker=DOCKER, fault=None, desktop_bind_translation=False):
        self.container, self.volume, self.network = container, volume, network
        self.image, self.releases, self.current = image, Path(releases), Path(current)
        self.state, self.docker, self.fault = Path(state), docker, fault
        self.next, self.previous = container + "-a3-next", container + "-a3-previous"
        # Docker Desktop rewrites WSL bind sources to an opaque daemon path.
        # Only the disposable sandbox enables this; PROD requires direct sources
        # and all content is verified by inventory digest regardless.
        self.desktop_bind_translation = desktop_bind_translation

    # -- bounded Docker access; never include stderr/arguments in diagnostics --
    def run(self, *args, input=None, timeout=120):
        process = subprocess.run([self.docker, *args], input=input,
                                 capture_output=True, timeout=timeout)
        if process.returncode:
            raise RuntimeAdapterError("docker-operation-failed")
        return process.stdout

    def inspect(self, name):
        try:
            raw = self.run("inspect", name)
        except RuntimeAdapterError:
            return None
        rows = json.loads(raw)
        _require(type(rows) is list and len(rows) == 1, "ambiguous-container")
        return rows[0]

    # -- release identity is the same custody contract as boot/upstream --
    def release(self):
        return upstream.resolve_release(self.current, self.releases)

    def manifest(self, release):
        raw = (release / "runtime-manifest.json").read_bytes()
        _require(hashlib.sha256(raw).hexdigest() == release.name.split("-")[1],
                 "manifest-identity-mismatch")
        return raw, json.loads(raw)

    @staticmethod
    def _mount_source(mount):
        return PurePosixPath(mount.get("Source", ""))

    def _source_matches(self, row, expected):
        actual = self._mount_source(row)
        if actual == expected:
            return True
        return (self.desktop_bind_translation
                and str(actual).startswith("/run/desktop/mnt/host/wsl/docker-desktop-bind-mounts/"))

    def release_of(self, info):
        rows = [m for m in info.get("Mounts") or []
                if str(m.get("Destination", "")).startswith(MOUNT_ROOT + "/")]
        core = [m for m in rows if m["Destination"] ==
                MOUNT_ROOT + "/wp-content/plugins/bakata-core"]
        _require(len(core) == 1, "ambiguous-release-mount")
        source = PurePosixPath(core[0]["Source"])
        marker = PurePosixPath("wp-content/plugins/bakata-core")
        if source.parts[-len(marker.parts):] == marker.parts:
            return PurePosixPath(*source.parts[:-len(marker.parts)])
        _require(self.desktop_bind_translation, "invalid-release-mount")
        # Docker Desktop hides the real source. The sandbox tags identity
        # explicitly; bytes remain independently verified by tree digest.
        labeled = (info.get("Config", {}).get("Labels") or {}).get("bakata.release")
        _require(isinstance(labeled, str) and upstream.RELEASE_NAME.fullmatch(labeled),
                 "invalid-release-label")
        return PurePosixPath(str(self.releases / labeled))

    def _validate(self, info, release):
        """Reject anything outside the one reviewed production profile."""
        _require(info.get("Name") in ("/" + self.container, "/" + self.next,
                                     "/" + self.previous), "unexpected-container-name")
        config, host = info.get("Config") or {}, info.get("HostConfig") or {}
        _require(config.get("Image") == self.image, "unexpected-container-image")
        _require(host.get("NetworkMode") == self.network, "unexpected-container-network")
        _require(host.get("PortBindings") in ({}, None), "unexpected-published-port")
        _require(host.get("Privileged") is False and not host.get("CapAdd")
                and not host.get("Devices") and host.get("AutoRemove") is False,
                "unexpected-container-privileges")
        _require((config.get("Labels") or {}).get("bakata.purpose") == upstream.PURPOSE,
                 "unexpected-container-purpose")
        if self.desktop_bind_translation:
            _require((config.get("Labels") or {}).get("bakata.release") == release.name,
                     "unexpected-release-label")
        _require((host.get("RestartPolicy") or {}).get("Name") in ("no", "unless-stopped"),
                 "unexpected-restart-policy")
        _require(host.get("ReadonlyRootfs") is False, "unexpected-rootfs")
        mounts = info.get("Mounts") or []
        by_target = {row["Destination"]: row for row in mounts}
        _require(len(by_target) == len(mounts), "duplicate-mount")
        expected = {MOUNT_ROOT}
        volume = by_target.get(MOUNT_ROOT)
        _require(volume and volume["Type"] == "volume" and volume["Name"] == self.volume
                 and volume["RW"] is True, "unexpected-data-volume")
        for relative in CODE_MOUNTS:
            path = MOUNT_ROOT + "/" + relative
            if relative in upstream.OPTIONAL_MOUNTS and path not in by_target:
                continue
            expected.add(path)
            row = by_target[path]
            _require(row["Type"] == "bind" and row["RW"] is False
                     and self._source_matches(row, PurePosixPath(str(release / relative))),
                     "unexpected-code-mount")
        _require(set(by_target) == expected, "unexpected-extra-mount")
        env = config.get("Env") or []
        _require(0 < len(env) <= 256 and sum(map(len, env)) <= MAX_ENV,
                 "invalid-container-environment")
        _require(any(row.startswith("WORDPRESS_DB_HOST=") for row in env)
                 and any(row.startswith("WORDPRESS_DB_NAME=") for row in env)
                 and any(row.startswith("WORDPRESS_DB_USER=") for row in env)
                 and any(row.startswith("WORDPRESS_DB_PASSWORD=") for row in env),
                 "incomplete-database-environment")
        return config, host

    # -- exact effective inventory, computed inside the consumer --
    @staticmethod
    def tree_digest(entries):
        value = hashlib.sha256()
        for path, sha, size in sorted(entries):
            value.update(f"{path}\0{sha}\0{size}\n".encode())
        return value.hexdigest()

    def expected_tree(self, manifest):
        prefixes = tuple(prefix.rstrip("/") + "/" for prefix in CODE_MOUNTS)
        entries = [(row["path"], row["sha256"], row["bytes"])
                   for row in manifest["files"]
                   if row["path"].startswith(prefixes)]
        _require(entries, "empty-code-inventory")
        return self.tree_digest(entries)

    PHP_TREE = r"""
$roots=%s;$rows=[];
foreach($roots as $root){
 if(!is_dir($root))exit(2);
 foreach(new RecursiveIteratorIterator(new RecursiveDirectoryIterator($root,
  FilesystemIterator::SKIP_DOTS)) as $file){
  if($file->isLink()||!$file->isFile())exit(3);
  $name=substr(str_replace('\\\\','/',$file->getPathname()),strlen('/var/www/html/'));
  $rows[$name]=hash_file('sha256',$file->getPathname())."\0".$file->getSize();}}
ksort($rows);$ctx=hash_init('sha256');
foreach($rows as $name=>$meta)hash_update($ctx,$name."\0".$meta."\n");
echo hash_final($ctx);
"""

    def php(self, name, code):
        return self.run("exec", name, "php", "-r", code, timeout=60).decode("ascii")

    def verify(self, name, release):
        info = self.inspect(name)
        _require(info is not None and info.get("State", {}).get("Running") is True,
                 "runtime-not-running")
        self._validate(info, release)
        _, manifest = self.manifest(release)
        roots = [MOUNT_ROOT + "/" + relative for relative in CODE_MOUNTS
                 if (release / relative).is_dir()]
        actual = self.php(name, self.PHP_TREE % json.dumps(roots))
        _require(actual == self.expected_tree(manifest), "effective-inventory-mismatch")
        web = self.php(name, r"""$c=@fsockopen('127.0.0.1',80,$e,$s,5);
if(!$c)exit(1);fwrite($c,"GET / HTTP/1.0\r\nHost: localhost\r\n\r\n");
$line=fgets($c);echo preg_match('#^HTTP/\S+\s+([0-9]{3})#',$line,$m)?$m[1]:0;""")
        _require(web in ("200", "301", "302"), "web-server-unavailable")
        db = self.php(name, r"""mysqli_report(MYSQLI_REPORT_OFF);
$host=getenv('WORDPRESS_DB_HOST');$port=3306;
if(str_contains($host,':'))[$host,$port]=explode(':',$host,2);
$m=@new mysqli($host,getenv('WORDPRESS_DB_USER'),getenv('WORDPRESS_DB_PASSWORD'),
 getenv('WORDPRESS_DB_NAME'),(int)$port);
if($m->connect_errno){echo 'err'.$m->connect_errno;exit(0);}$r=$m->query('SELECT 1');
echo $r&&(int)$r->fetch_row()[0]===1?'ok':'bad';""")
        _require(db == "ok", "database-unavailable")
        return info["Id"]

    # -- preserve identity/config without printing or retaining secrets --
    def create(self, name, template, release):
        config, host = self._validate(template, self.release_of(template))
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        _require(not self.state.is_symlink()
                and self.state.stat().st_uid == getattr(os, "geteuid", lambda: 0)()
                and stat.S_IMODE(self.state.stat().st_mode) == 0o700,
                "unsafe-adapter-state")
        envdir = Path(tempfile.mkdtemp(prefix=".env-", dir=self.state))
        try:
            envfile = envdir / "container.env"
            descriptor = os.open(envfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                 | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(("\n".join(config["Env"]) + "\n").encode())
                stream.flush()
                os.fsync(stream.fileno())
            args = ["create", "--name", name, "--network", self.network]
            own = {self.container, name, template.get("Id", "")[:12]}
            aliases = ((template.get("NetworkSettings") or {}).get("Networks", {})
                       .get(self.network, {}).get("Aliases") or [])
            for alias in aliases:
                if alias in own:
                    continue
                _require(isinstance(alias, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,63}", alias),
                         "unsafe-network-alias")
                args += ["--network-alias", alias]
            args += ["--env-file", str(envfile)]
            if config.get("User"):
                args += ["--user", config["User"]]
            if config.get("WorkingDir"):
                args += ["--workdir", config["WorkingDir"]]
            for key, value in sorted((config.get("Labels") or {}).items()):
                if key != "bakata.release":
                    args += ["--label", key + "=" + value]
            if self.desktop_bind_translation:
                args += ["--label", "bakata.release=" + release.name]
            args += ["--restart", (host.get("RestartPolicy") or {}).get("Name") or "no"]
            if host.get("Memory"):
                args += ["--memory", str(host["Memory"])]
            if host.get("NanoCpus"):
                args += ["--cpus", f"{host['NanoCpus'] / 1e9:.3f}"]
            health = config.get("Healthcheck")
            if health is None or health.get("Test") == ["NONE"]:
                args += ["--no-healthcheck"]
            elif health:
                raise RuntimeAdapterError("unsupported-healthcheck")
            args += ["--mount", f"type=volume,source={self.volume},target={MOUNT_ROOT}"]
            for relative in CODE_MOUNTS:
                if (release / relative).is_dir():
                    args += ["--mount", "type=bind,source=" + str(release / relative)
                             + ",target=" + MOUNT_ROOT + "/" + relative + ",readonly"]
            entrypoint = config.get("Entrypoint")
            if entrypoint:
                _require(len(entrypoint) == 1, "unsupported-entrypoint")
                args += ["--entrypoint", entrypoint[0]]
            args.append(self.image)
            args.extend(config.get("Cmd") or [])
            self.run(*args)
        finally:
            shutil.rmtree(envdir, ignore_errors=True)

    def stop(self, name, timeout=20):
        if self.inspect(name):
            self.run("stop", "--time", str(timeout), name, timeout=timeout + 15)

    def remove(self, name):
        if self.inspect(name):
            self.run("rm", "-f", name)

    def start(self, name):
        self.run("start", name)

    def rename(self, old, new):
        self.run("rename", old, new)

    def _clean_next(self, release):
        stale = self.inspect(self.next)
        if stale is not None:
            try:
                self._validate(stale, release)
            except RuntimeAdapterError:
                mounts = {m["Destination"] for m in stale.get("Mounts") or []}
                _require((stale.get("Config", {}).get("Labels") or {}).get("bakata.purpose")
                         == upstream.PURPOSE and MOUNT_ROOT in mounts,
                         "foreign-staging-container")
            self.remove(self.next)

    def reconcile(self, release):
        """Recover only states produced by an interrupted adapter swap."""
        previous, canonical = self.inspect(self.previous), self.inspect(self.container)
        if previous is not None:
            self._validate(previous, release)
            if canonical is None:
                self.rename(self.previous, self.container)
            else:
                try:
                    self._validate(canonical, release)
                except RuntimeAdapterError:
                    self.stop(self.container)
                    self._clean_next(release)
                    self.rename(self.container, self.next)
                    self.rename(self.previous, self.container)
            self.start(self.container)
            self.verify(self.container, release)
            self.remove(self.next)
            self.remove(self.previous)
        else:
            self._clean_next(release)
        _require(self.inspect(self.container) is not None, "missing-canonical-container")

    def _restore(self, previous_release):
        if self.inspect(self.previous) is not None:
            if self.inspect(self.container) is not None:
                self.stop(self.container)
                self.remove(self.next)
                self.rename(self.container, self.next)
            self.rename(self.previous, self.container)
        self.start(self.container)
        self.verify(self.container, previous_release)
        self.remove(self.next)

    def apply(self, release):
        """Idempotent, lock-held callback: exact release or explicit failure."""
        release = Path(release)
        _require(self.release() == release, "release-does-not-match-current")
        self.reconcile(release)
        canonical = self.inspect(self.container)
        _require(canonical is not None, "missing-canonical-container")
        try:
            self._validate(canonical, release)
        except RuntimeAdapterError:
            previous_release = self.release_of(canonical)
            _require(previous_release.parent == PurePosixPath(str(self.releases))
                     and upstream.RELEASE_NAME.fullmatch(previous_release.name),
                     "unexpected-previous-release")
            self.create(self.next, canonical, release)
            try:
                self.stop(self.container)
                if self.fault:
                    self.fault("after-stop")
                self.start(self.next)
                self.verify(self.next, release)
                self.stop(self.next)
                self.rename(self.container, self.previous)
                self.rename(self.next, self.container)
                self.start(self.container)
                identity = self.verify(self.container, release)
                self.remove(self.previous)
                return identity
            except BaseException as exc:
                if not isinstance(exc, Exception):
                    # A killed process leaves the durable journal and container
                    # state for `recover`; never claim a completed rollback.
                    raise
                try:
                    self._restore(previous_release)
                except BaseException as recovery:
                    raise RuntimeAdapterError("runtime-rollback-unverified") from recovery
                if isinstance(exc, RuntimeAdapterError):
                    raise RuntimeAdapterError("runtime-swap-failed-rolled-back") from exc
                raise
        if canonical.get("State", {}).get("Running") is not True:
            self.start(self.container)
        return self.verify(self.container, release)


def install_runtime_apply(*, sha, correlation_id, **kwargs):
    """Wire the reviewed adapter into the existing fixed-path executor."""
    from bakata_prod_release_executor import cli_install
    adapter = RuntimeAdapter(**kwargs)
    return cli_install(sha=sha, correlation_id=correlation_id,
                       runtime_apply=adapter.apply, migration_policy="no-data-change")

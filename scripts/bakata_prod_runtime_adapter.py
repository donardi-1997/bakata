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
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import time

import bakata_prod_upstream as upstream

WP_IMAGE = upstream.WP_IMAGE
RELEASES = upstream.RELEASES
CURRENT = upstream.CURRENT
CONTAINER = upstream.WP
VOLUME = upstream.WP_VOLUME
NETWORK = upstream.NETWORK
STATE = Path("/var/lib/bakata-prod-runtime-adapter")
LEGACY_STATE = Path("/run/bakata-prod-runtime-adapter")
DOCKER = "/usr/bin/docker"
MOUNT_ROOT = "/var/www/html"
CODE_MOUNTS = (*upstream.CODE_MOUNTS, *upstream.OPTIONAL_MOUNTS)
COMMERCE = upstream.COMMERCE
MAX_ENV = 1024 * 1024
STATE_SCHEMA = "bakata-runtime-swap-v2"
LEGACY_STATE_SCHEMA = "bakata-runtime-swap-v1"
STATE_KEYS = frozenset({"schema", "container", "release", "ip", "commerce"})
LEGACY_STATE_KEYS = frozenset({"schema", "container", "release", "ip"})


class RuntimeAdapterError(RuntimeError):
    """Sanitized failure; callers latch reconciliation, never print secrets."""


def _require(ok, reason):
    if not ok:
        raise RuntimeAdapterError(reason)


class RuntimeAdapter:
    def __init__(self, *, container=CONTAINER, volume=VOLUME, network=NETWORK,
                 image=WP_IMAGE, releases=RELEASES, current=CURRENT, state=STATE,
                 docker=DOCKER, fault=None, desktop_bind_translation=False,
                 commerce=COMMERCE, primary_address=upstream.WP_ADDRESS,
                 database=upstream.DB):
        self.container, self.volume, self.network = container, volume, network
        self.image, self.releases, self.current = image, Path(releases), Path(current)
        self.state, self.docker, self.fault = Path(state), docker, fault
        try:
            primary = ipaddress.ip_address(primary_address)
        except (ipaddress.AddressValueError, ValueError):
            raise RuntimeAdapterError("invalid-primary-address")
        _require(primary.version == 4 and primary.is_private, "invalid-primary-address")
        _require(isinstance(database, str)
                 and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", database),
                 "invalid-database-name")
        self.primary_address, self.database = str(primary), database
        if isinstance(commerce, dict):
            commerce = upstream.Commerce(**commerce)
        elif isinstance(commerce, (list, tuple)) and not isinstance(commerce, str):
            commerce = upstream.Commerce(*commerce)
        _require(isinstance(commerce, upstream.Commerce)
                 and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", commerce.network)
                 and PurePosixPath(commerce.mount_source).is_absolute()
                 and PurePosixPath(commerce.mount_target).is_absolute(),
                 "invalid-commerce-profile")
        try:
            subnet = ipaddress.ip_network(commerce.subnet)
            address = ipaddress.ip_address(commerce.address)
        except (ipaddress.AddressValueError, ipaddress.NetmaskValueError, ValueError):
            raise RuntimeAdapterError("invalid-commerce-profile")
        _require(subnet.version == 4 and address.version == 4 and address.is_private
                 and address in subnet and address not in (subnet.network_address,
                                                          subnet.broadcast_address),
                 "invalid-commerce-profile")
        self.commerce = commerce._replace(subnet=subnet, address=str(address))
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

    def _attached(self, info):
        return self.commerce.network in ((info.get("NetworkSettings") or {})
                                         .get("Networks") or {})

    def _validate(self, info, release, connected=True, without_commerce_mount=False):
        """Reject anything outside the reviewed production profiles.

        ``connected`` is relaxed only by recovery paths that validate a
        container between an intentional disconnect and its reconnect.
        ``without_commerce_mount`` is only for the one-time adoption of a
        container that already joined commerce before the reviewed mount
        existed; every other mount and identity remains exact.
        """
        _require(info.get("Name") in ("/" + self.container, "/" + self.next,
                                     "/" + self.previous), "unexpected-container-name")
        config, host = info.get("Config") or {}, info.get("HostConfig") or {}
        _require(config.get("Image") == self.image, "unexpected-container-image")
        _require(host.get("NetworkMode") == self.network, "unexpected-container-network")
        networks = (info.get("NetworkSettings") or {}).get("Networks") or {}
        _require(isinstance(networks, dict)
                 and set(networks) <= {self.network, self.commerce.network}
                 and (not connected or self.network in networks),
                 "unexpected-container-network")
        attached = self.commerce.network in networks
        if attached:
            address = networks[self.commerce.network].get("IPAddress")
            # A stopped container keeps its saved endpoint but loses the live
            # address; recovery validates it and verify() rechecks it hot.
            _require(address == self.commerce.address if connected
                     else address in ("", None, self.commerce.address),
                     "unexpected-commerce-address")
        _require(host.get("PortBindings") in ({}, None, upstream.WP_PORTS),
                 "unexpected-published-port")
        _require(host.get("Privileged") is False and not host.get("CapAdd")
                and not host.get("Devices") and host.get("AutoRemove") is False,
                "unexpected-container-privileges")
        _require(((config.get("Labels") or {}).get("bakata.purpose") or "") == (upstream.PURPOSE or ""),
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
        commerce = by_target.get(self.commerce.mount_target)
        if without_commerce_mount:
            _require(commerce is None, "unexpected-commerce-mount")
        elif attached or (not connected and commerce is not None):
            _require(commerce is not None and commerce["Type"] == "bind"
                     and commerce["RW"] is False
                     and self._source_matches(commerce,
                                              PurePosixPath(self.commerce.mount_source)),
                     "unexpected-commerce-mount")
            expected.add(self.commerce.mount_target)
        else:
            _require(commerce is None, "unexpected-commerce-mount")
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

    WEB_USER = "www-data"
    COMMERCE_PROXY = "https://bakata-commerce-proxy:8443"
    # Runs inside the consumer as the web user. It mirrors CatalogProxy's client
    # contract and emits only ok/invalid: never a credential, path or file body.
    COMMERCE_CLIENT = r"""
$root=%s;$proxy=%s;
function bakata_pem($path){
 if(!is_string($path)||$path===''||!is_file($path)||!is_readable($path))return false;
 $raw=@file_get_contents($path);
 if(!is_string($raw)||$raw===''||strlen($raw)>1048576)return false;
 $count=preg_match_all('/-----BEGIN CERTIFICATE-----\s*(.*?)\s*-----END CERTIFICATE-----/s',
  $raw,$m);
 if(!is_int($count)||$count<1)return false;
 foreach($m[1] as $encoded){
  $decoded=base64_decode((string)preg_replace('/\s+/','',$encoded),true);
  if($decoded===false||$decoded==='')return false;}
 return true;}
$raw=@file_get_contents($root.'/config.json');
if(!is_string($raw)||strlen($raw)>65536){echo 'invalid';exit;}
$config=json_decode($raw);
if(!($config instanceof stdClass)){echo 'invalid';exit;}
if(($config->proxy??null)!==$proxy){echo 'invalid';exit;}
$credential=$config->credential??null;
if(!is_string($credential)||substr($credential,0,10)!=='wordpress:'
 ||strlen($credential)===10||preg_match('/[\x00-\x1f\x7f]/',$credential)===1){
 echo 'invalid';exit;}
if(!bakata_pem($root.'/proxy-ca.pem')||!bakata_pem($config->proxy_ca??null)
 ||!bakata_pem($config->provider_ca??null)){echo 'invalid';exit;}
echo 'ok';
"""

    def php(self, name, code, *, timeout=60, user=None):
        args = ["exec"]
        if user is not None:
            args += ["--user", user]
        args += [name, "php", "-r", code]
        return self.run(*args, timeout=timeout).decode("ascii")

    def _commerce_client(self, name):
        """Validate the mounted client material as the web user, without echoing it."""
        code = self.COMMERCE_CLIENT % (
            json.dumps(self.commerce.mount_target), json.dumps(self.COMMERCE_PROXY))
        try:
            value = self.php(name, code, user=self.WEB_USER)
        except RuntimeAdapterError as exc:
            raise RuntimeAdapterError("commerce-client-invalid") from exc
        _require(value.strip() == "ok", "commerce-client-invalid")

    def _commerce_network(self):
        rows = json.loads(self.run("network", "inspect", self.commerce.network))
        _require(type(rows) is list and len(rows) == 1, "ambiguous-commerce-network")
        try:
            upstream.require_commerce_network(rows[0], self.commerce)
        except ValueError as exc:
            raise RuntimeAdapterError(str(exc)) from exc
        return rows[0]

    def verify(self, name, release, without_commerce_mount=False):
        release = Path(release)
        info = self.inspect(name)
        _require(info is not None and info.get("State", {}).get("Running") is True,
                 "runtime-not-running")
        self._validate(info, release, without_commerce_mount=without_commerce_mount)
        if self._attached(info):
            self._commerce_network()
            if not without_commerce_mount:
                self._commerce_client(name)
        _, manifest = self.manifest(release)
        roots = [MOUNT_ROOT + "/" + relative for relative in CODE_MOUNTS
                 if (release / relative).is_dir()]
        actual = self.php(name, self.PHP_TREE % json.dumps(roots))
        _require(actual == self.expected_tree(manifest), "effective-inventory-mismatch")
        self._retry_php(name, r"""$c=@fsockopen('127.0.0.1',80,$e,$s,5);
if(!$c){echo 'retry';exit(0);}stream_set_timeout($c,3);
fwrite($c,"GET / HTTP/1.0\r\nHost: localhost\r\n\r\n");
$line=fgets($c);echo preg_match('#^HTTP/\S+\s+([0-9]{3})#',$line,$m)?$m[1]:0;""",
                       {"200", "301", "302"}, "web-server-unavailable")
        self._retry_php(name, r"""mysqli_report(MYSQLI_REPORT_OFF);
$host=getenv('WORDPRESS_DB_HOST');$port=3306;
if(str_contains($host,':'))[$host,$port]=explode(':',$host,2);
$m=mysqli_init();$m->options(MYSQLI_OPT_CONNECT_TIMEOUT,3);
@$m->real_connect($host,getenv('WORDPRESS_DB_USER'),getenv('WORDPRESS_DB_PASSWORD'),
 getenv('WORDPRESS_DB_NAME'),(int)$port);
if($m->connect_errno){echo 'err'.$m->connect_errno;exit(0);}$r=$m->query('SELECT 1');
if($r===false){echo 'err'.$m->errno;exit(0);}
echo $r&&(int)$r->fetch_row()[0]===1?'ok':'bad';""",
                       {"ok"}, "database-unavailable")
        return info["Id"]

    def _retry_php(self, name, code, accepted, reason, budget=60):
        """Deadline covers calls and capped backoff; diagnostics contain no output."""
        deadline = time.monotonic() + budget
        delay, attempts, last = 0.25, 0, "not-started"
        transient = {"retry", "0", "500", "502", "503", "504",
                     "err2002", "err2003", "err2006", "err2013"}
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            attempts += 1
            try:
                value = self.php(name, code, timeout=min(5, remaining))
            except subprocess.TimeoutExpired:
                value = "retry"
            # Docker exec/configuration failures are not evidence of a transient
            # application condition. Preserve them instead of hiding them.
            if value in accepted:
                if time.monotonic() <= deadline:
                    return value
                break
            if value not in transient:
                raise RuntimeAdapterError(reason + "-permanent")
            last = "probe-timeout-or-unavailable"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 2)
        raise RuntimeAdapterError(f"{reason}-deadline:attempts={attempts}:last={last}")

    # -- preserve identity/config without printing or retaining secrets --
    def create(self, name, template, release, address=None, adopt=False):
        config, host = self._validate(template, self.release_of(template),
                                     without_commerce_mount=adopt)
        attached = self._attached(template)
        if adopt:
            _require(attached, "adopt-commerce-network-missing")
        if attached:
            self._commerce_network()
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
            if address is not None:
                try:
                    parsed_address = ipaddress.IPv4Address(address)
                except (ipaddress.AddressValueError, ValueError):
                    raise RuntimeAdapterError("invalid-container-address")
                _require(parsed_address.is_private, "invalid-container-address")
                args += ["--ip", address]
            own = {self.container, name, template.get("Id", "")[:12]}
            aliases = ((template.get("NetworkSettings") or {}).get("Networks", {})
                       .get(self.network, {}).get("Aliases") or [])
            for alias in aliases:
                if alias in own:
                    continue
                _require(isinstance(alias, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,63}", alias),
                         "unsafe-network-alias")
                args += ["--network-alias", alias]
            # PortBindings on the live container is legacy metadata: the host
            # proxy owns 127.0.0.1:8080 and `docker port` is empty. Never
            # recreate a publish binding.
            args += ["--env-file", str(envfile)]
            if config.get("User"):
                args += ["--user", config["User"]]
            if config.get("WorkingDir"):
                args += ["--workdir", config["WorkingDir"]]
            for key, value in sorted((config.get("Labels") or {}).items()):
                if key == "bakata.release" or value is None:
                    continue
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
            if attached:
                args += ["--mount", "type=bind,source=" + self.commerce.mount_source
                         + ",target=" + self.commerce.mount_target + ",readonly"]
            entrypoint = config.get("Entrypoint")
            if entrypoint:
                _require(len(entrypoint) == 1, "unsupported-entrypoint")
                args += ["--entrypoint", entrypoint[0]]
            args.append(self.image)
            args.extend(config.get("Cmd") or [])
            self.run(*args)
            if attached:
                self.run("network", "connect", "--ip", self.commerce.address,
                         self.commerce.network, name)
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
        self._free_staging_address()

    def _state_path(self):
        return self.state / "swap.json"

    def _write_state(self, value):
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.state.lstat()
        _require(not self.state.is_symlink()
                 and info.st_uid == getattr(os, "geteuid", lambda: 0)()
                 and stat.S_IMODE(info.st_mode) == 0o700, "unsafe-adapter-state")
        raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        _require(len(raw) <= 4096, "swap-state-too-large")
        staging = self.state / ".swap.tmp"
        _require(not staging.exists() and not staging.is_symlink(), "stale-swap-state")
        descriptor = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staging, self._state_path())
        if os.name == "posix":
            directory = os.open(self.state, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

    def _read_state(self):
        durable = self._read_state_file(self._state_path())
        if self.state != STATE:
            return durable
        legacy_path = LEGACY_STATE / "swap.json"
        legacy = self._read_state_file(legacy_path)
        _require(durable is None or legacy is None or durable == legacy,
                 "conflicting-swap-state")
        if legacy is not None:
            if durable is None:
                self._write_state(legacy)
            legacy_path.unlink()
            directory = os.open(LEGACY_STATE, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return durable or legacy

    def _read_state_file(self, path):
        if not path.exists():
            _require(not path.is_symlink(), "unsafe-swap-state")
            return None
        parent = path.parent.lstat()
        _require(not path.parent.is_symlink() and stat.S_ISDIR(parent.st_mode)
                 and (os.name != "posix" or (parent.st_uid == os.geteuid()
                                            and stat.S_IMODE(parent.st_mode) == 0o700)),
                 "unsafe-adapter-state")
        info = path.lstat()
        _require(not path.is_symlink() and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                 and 0 < info.st_size <= 4096
                 and (os.name != "posix" or (info.st_uid == os.geteuid()
                                            and stat.S_IMODE(info.st_mode) == 0o600)),
                 "unsafe-swap-state")
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as stream:
            current = os.fstat(stream.fileno())
            _require((current.st_ino, current.st_dev, current.st_size)
                     == (info.st_ino, info.st_dev, info.st_size), "swap-state-changed")
            raw = stream.read(4097)
        data = json.loads(raw)
        _require(type(data) is dict, "invalid-swap-state")
        if data.get("schema") == LEGACY_STATE_SCHEMA:
            # A v1 journal can only describe the default single-network
            # profile: commerce support did not exist when it was written.
            _require(set(data) == LEGACY_STATE_KEYS, "invalid-swap-state")
            commerce = None
        else:
            _require(set(data) == STATE_KEYS and data.get("schema") == STATE_SCHEMA
                     and (data.get("commerce") is None
                          or isinstance(data.get("commerce"), str)),
                     "invalid-swap-state")
            commerce = data["commerce"]
        _require(data.get("container") == self.container
                 and isinstance(data.get("release"), str)
                 and upstream.RELEASE_NAME.fullmatch(data["release"]) is not None
                 and isinstance(data.get("ip"), str), "invalid-swap-state")
        try:
            address = ipaddress.IPv4Address(data["ip"])
            commerce = ipaddress.IPv4Address(commerce) if commerce is not None else None
        except (ipaddress.AddressValueError, ValueError):
            raise RuntimeAdapterError("invalid-swap-state")
        _require(address.is_private and (commerce is None or commerce.is_private),
                 "invalid-swap-state")
        return {"schema": STATE_SCHEMA, "container": self.container,
                "release": data["release"], "ip": data["ip"],
                "commerce": str(commerce) if commerce is not None else None}

    def _clear_state(self):
        path = self._state_path()
        if path.exists():
            path.unlink()
            if os.name == "posix":
                directory = os.open(self.state, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)

    def _matches(self, info, release):
        try:
            # An interrupted swap can leave a container intentionally detached.
            self._validate(info, release, connected=False)
            return True
        except RuntimeAdapterError:
            return False

    def _free_staging_address(self):
        staging = self.inspect(self.next)
        if staging is not None:
            release = self.release_of(staging)
            _require(release.parent == PurePosixPath(str(self.releases)),
                     "foreign-staging-release")
            self._validate(staging, Path(str(release)), connected=False)
            self.remove(self.next)

    def _ensure_endpoints(self, name, address, commerce):
        """Reattach the journaled endpoints exactly once; never invent another."""
        networks = (self.inspect(name).get("NetworkSettings") or {}).get("Networks") or {}
        if self.network not in networks:
            _require(address is not None, "missing-reconnect-address")
            self.run("network", "connect", "--ip", address, self.network, name)
            networks = {**networks, self.network: {"IPAddress": address}}
        elif address is not None:
            _require(networks[self.network].get("IPAddress") == address,
                     "restored-address-mismatch")
        endpoint = networks.get(self.commerce.network)
        if commerce is not None:
            _require(commerce == self.commerce.address,
                     "restored-commerce-address-mismatch")
            if endpoint is None:
                self.run("network", "connect", "--ip", commerce,
                         self.commerce.network, name)
            elif endpoint.get("IPAddress"):
                _require(endpoint["IPAddress"] == commerce,
                         "restored-commerce-address-mismatch")
            # A saved endpoint with no live address is restored by `start`;
            # verify() enforces the exact address afterwards.
        else:
            _require(endpoint is None, "unexpected-commerce-endpoint")

    def reconcile(self, release):
        """Recover only states produced by an interrupted adapter swap."""
        state = self._read_state()
        if state is not None:
            recorded = self.releases / state["release"]
            _require(recorded.parent == self.releases
                     and upstream.RELEASE_NAME.fullmatch(recorded.name) is not None,
                     "unexpected-previous-release")
            canonical, previous = self.inspect(self.container), self.inspect(self.previous)
            if canonical is None and previous is not None:
                self.rename(self.previous, self.container)
                canonical = self.inspect(self.container)
            if canonical is not None and not self._matches(canonical, recorded):
                _require(previous is not None and self._matches(previous, recorded),
                         "ambiguous-interrupted-runtime")
                self._validate(canonical, Path(str(self.release_of(canonical))),
                               connected=False)
                self.stop(self.container)
                self._free_staging_address()
                self.rename(self.container, self.next)
                # Free the reused addresses before reconnecting the old consumer.
                self._free_staging_address()
                self.rename(self.previous, self.container)
                canonical = self.inspect(self.container)
            _require(canonical is not None, "missing-interrupted-runtime")
            self._free_staging_address()
            self._ensure_endpoints(self.container, state["ip"], state["commerce"])
            self.start(self.container)
            self.verify(self.container, recorded)
            self._free_staging_address()
            self.remove(self.previous)
            self._clear_state()
        previous, canonical = self.inspect(self.previous), self.inspect(self.container)
        if previous is not None:
            self._validate(previous, release, connected=False)
            if canonical is None:
                self.rename(self.previous, self.container)
            else:
                try:
                    self._validate(canonical, release)
                except RuntimeAdapterError:
                    self._validate(canonical, Path(str(self.release_of(canonical))),
                                   connected=False)
                    self.stop(self.container)
                    self._clean_next(release)
                    self.rename(self.container, self.next)
                    self.rename(self.previous, self.container)
            self.start(self.container)
            self.verify(self.container, release)
            self._free_staging_address()
            self.remove(self.previous)
        else:
            _require(canonical is not None
                     and self.network in ((canonical.get("NetworkSettings") or {}).get("Networks") or {}),
                     "ambiguous-disconnected-runtime")
            self._clean_next(release)
        _require(self.inspect(self.container) is not None, "missing-canonical-container")

    def _restore(self, previous_release, address=None, commerce=None,
                 restored_without_commerce_mount=False):
        if address is None or commerce is None:
            state = self._read_state() or {}
            address = state.get("ip") if address is None else address
            commerce = state.get("commerce") if commerce is None else commerce
        previous = self.inspect(self.previous)
        if previous is not None:
            self._validate(previous, Path(previous_release), connected=False,
                           without_commerce_mount=restored_without_commerce_mount)
            canonical = self.inspect(self.container)
            if canonical is not None:
                self._validate(canonical, Path(str(self.release_of(canonical))),
                               connected=False)
                self.stop(self.container)
                self._free_staging_address()
                self.rename(self.container, self.next)
            self.rename(self.previous, self.container)
        else:
            # A failed pre-rename swap may still hold the reused addresses.
            self._free_staging_address()
        canonical = self.inspect(self.container)
        _require(canonical is not None, "previous-container-lost")
        self._validate(canonical, Path(previous_release), connected=False,
                       without_commerce_mount=restored_without_commerce_mount)
        self._free_staging_address()
        self._ensure_endpoints(self.container, address, commerce)
        self.start(self.container)
        self.verify(self.container, previous_release,
                    without_commerce_mount=restored_without_commerce_mount)
        self._free_staging_address()

    def _require_primary_address(self, info):
        networks = (info.get("NetworkSettings") or {}).get("Networks") or {}
        _require(networks.get(self.network, {}).get("IPAddress") == self.primary_address,
                 "adopt-primary-address-mismatch")

    def adopt_commerce(self):
        """One-time reviewed adoption of the commerce client profile.

        The canonical container must be running with exactly the primary
        network at ``primary_address`` and the internal commerce network at
        the reviewed address. The only permitted deviation is the absent
        commerce PKI mount; image, volume, read-only release binds, env,
        labels, restart policy and the absence of published ports stay exact.
        No pending swap journal, ``-a3-next`` or ``-a3-previous`` may exist.
        When the mount is already present this is an idempotent no-op.

        Invocation (root on the production host, holding the same ops lock as
        the release executor; the adapter has no separate CLI)::

            python3 -c 'from bakata_prod_runtime_adapter import RuntimeAdapter; \\
                print(RuntimeAdapter().adopt_commerce())'

        Success keeps the old container as ``-a3-previous`` (stopped and
        disconnected) for rollback; the next successful swap/reconcile retires
        it. The journal is cleared only after the new runtime is verified.
        """
        release = self.release()
        canonical = self.inspect(self.container)
        _require(canonical is not None, "missing-canonical-container")
        _require(canonical.get("State", {}).get("Running") is True, "runtime-not-running")
        _require(self._read_state() is None, "adopt-blocked-by-journal")
        attached = self._attached(canonical)
        if attached:
            try:
                self._validate(canonical, release)
            except RuntimeAdapterError:
                pass
            else:
                self._require_primary_address(canonical)
                return canonical["Id"]
        self._validate(canonical, release, without_commerce_mount=True)
        _require(attached, "adopt-commerce-network-missing")
        self._require_primary_address(canonical)
        _require(self.inspect(self.next) is None and self.inspect(self.previous) is None,
                 "adopt-staging-present")
        commerce_network = self._commerce_network()
        _require(not any(member.get("Name") == self.database
                         for member in (commerce_network.get("Containers") or {}).values()),
                 "adopt-database-on-commerce")
        previous_release = self.release_of(canonical)
        _require(previous_release.parent == PurePosixPath(str(self.releases))
                 and upstream.RELEASE_NAME.fullmatch(previous_release.name) is not None,
                 "unexpected-previous-release")
        networks = (canonical.get("NetworkSettings") or {}).get("Networks") or {}
        address = networks[self.network]["IPAddress"]
        commerce = networks[self.commerce.network]["IPAddress"]
        self._write_state({"schema": STATE_SCHEMA, "container": self.container,
                           "release": previous_release.name, "ip": address,
                           "commerce": commerce})
        try:
            self.stop(self.container)
            self.run("network", "disconnect", self.network, self.container)
            self.run("network", "disconnect", self.commerce.network, self.container)
            self.create(self.next, canonical, release, address=address, adopt=True)
            if self.fault:
                self.fault("after-disconnect")
            self.start(self.next)
            self.verify(self.next, release)
            self.stop(self.next)
            self.rename(self.container, self.previous)
            self.rename(self.next, self.container)
            self.start(self.container)
            identity = self.verify(self.container, release)
            self._clear_state()
            return identity
        except BaseException as exc:
            if not isinstance(exc, Exception):
                # A killed process leaves the durable journal for `recover`.
                raise
            try:
                self._restore(previous_release, address, commerce,
                              restored_without_commerce_mount=True)
            except BaseException as recovery:
                raise RuntimeAdapterError("runtime-adopt-rollback-unverified") from recovery
            self._clear_state()
            if isinstance(exc, RuntimeAdapterError):
                raise RuntimeAdapterError("runtime-adopt-failed-rolled-back") from exc
            raise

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
                     and upstream.RELEASE_NAME.fullmatch(previous_release.name) is not None,
                     "unexpected-previous-release")
            # Never mutate a runtime that is not itself the reviewed profile.
            self._validate(canonical, Path(str(previous_release)))
            networks = (canonical.get("NetworkSettings") or {}).get("Networks") or {}
            address = networks.get(self.network, {}).get("IPAddress")
            _require(isinstance(address, str), "missing-previous-address")
            try:
                parsed = ipaddress.IPv4Address(address)
            except (ipaddress.AddressValueError, ValueError):
                raise RuntimeAdapterError("invalid-previous-address")
            _require(parsed.is_private, "invalid-previous-address")
            commerce = networks.get(self.commerce.network, {}).get("IPAddress")
            if commerce is not None:
                _require(commerce == self.commerce.address,
                         "unexpected-commerce-address")
            # The upstream proxy keeps this address; the replacement must reuse
            # it so B4 smoke validates the new runtime, not a lost endpoint.
            self._write_state({"schema": STATE_SCHEMA, "container": self.container,
                               "release": previous_release.name, "ip": address,
                               "commerce": commerce})
            try:
                self.stop(self.container)
                self.run("network", "disconnect", self.network, self.container)
                if commerce is not None:
                    self.run("network", "disconnect", self.commerce.network,
                             self.container)
                self.create(self.next, canonical, release, address=address)
                if self.fault:
                    self.fault("after-disconnect")
                self.start(self.next)
                self.verify(self.next, release)
                self.stop(self.next)
                self.rename(self.container, self.previous)
                self.rename(self.next, self.container)
                self.start(self.container)
                identity = self.verify(self.container, release)
                self.remove(self.previous)
                self._clear_state()
                return identity
            except BaseException as exc:
                if not isinstance(exc, Exception):
                    # A killed process leaves the durable journal and container
                    # state for `recover`; never claim a completed rollback.
                    raise
                try:
                    self._restore(previous_release, address, commerce)
                except BaseException as recovery:
                    raise RuntimeAdapterError("runtime-rollback-unverified") from recovery
                self._clear_state()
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

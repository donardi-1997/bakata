"""Own host credentials helper: provisioned signer -> 0600 cred file.

Replaces the host's dependence on the SSM agent's ``/root/.aws`` credentials
for the Host Agent split. The contract, all fixed by *provisioning* (a
root-owned config file installed by the operator, never by a slot payload):

- ``signer_command`` / ``signer_args``: the absolute signer argv. No shell.
  ``{certificate}``, ``{key}``, ``{trust_anchor}``, ``{profile_arn}``,
  ``{role}`` and ``{ttl_seconds}`` placeholders may be used in args. This
  module invents no binary: A3 provisions the real Roles Anywhere signing
  helper (or a reviewed wrapper around it) and records its exact argv here.
- ``certificate`` / ``key`` / ``trust_anchor`` / ``profile_arn``: per-role
  Roles Anywhere material (CN per role, 900 s sessions).
- ``credentials_file``: the absolute path the helper maintains for boto3.

The signer must print one JSON object to stdout (AWS ``credential-process``
shape): ``AccessKeyId``, ``SecretAccessKey``, ``SessionToken`` and
``Expiration`` (ISO-8601 or epoch seconds); snake_case spellings are also
accepted. Output is validated (present, unexpired beyond the refresh
margin, not longer-lived than the provisioned TTL) and written as a
standard shared-credentials INI file with mode 0600, atomically (temp
file, file fsync, rename, directory fsync). A non-secret sidecar
(``<credentials_file>.metadata.json``) records role, access-key id,
expiry and the generation digest of the managed file bytes, so
freshness can be decided without re-running the signer. At opening,
*both* files must be regular, non-symlink, exactly ``0600`` (POSIX)
and owned by the expected provisioning uid (config ``owner_uid``, or
the service process's effective uid) with matching generation and an
expiry inside the provisioned TTL; anything else is rejected and the
pair is never served mixed or long-lived.

Fail closed: a missing/failing/invalid/expired signer, an invalid config
or an unwritable target is an error with no fallback to SSM, IMDS, a
default profile or ``/root/.aws`` anything, and the managed credential
files are removed. Only metadata (role, expiry, access-key id) is ever
printed. This module imports no AWS SDK.
"""
import argparse
import configparser
import datetime as dt
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

SCHEMA = "bakata-host-agent-credentials-v1"
META_SCHEMA = "bakata-host-agent-credentials-meta-v1"
TTL_SECONDS = 900
REFRESH_MARGIN_SECONDS = 120
MAX_CONFIG_BYTES = 16384
MAX_SIGNER_BYTES = 65536
SIGNER_TIMEOUT_SECONDS = 30
ROLES = frozenset(("poller", "executor"))
_REGION = re.compile(r"[a-z0-9-]{2,32}")
_FIELDS = frozenset((
    "schema", "role", "signer_command", "signer_args", "certificate", "key",
    "trust_anchor", "profile_arn", "credentials_file", "ttl_seconds",
    "refresh_margin_seconds", "region", "owner_uid"))
SERVICE_USERS = ("bakata-poller", "bakata-executor")
_REQUIRED = frozenset((
    "schema", "role", "signer_command", "certificate", "key", "trust_anchor",
    "profile_arn", "credentials_file"))
_PLACEHOLDERS = ("certificate", "key", "trust_anchor", "profile_arn",
                 "role", "ttl_seconds")


class CredentialsError(RuntimeError):
    """Fail closed; ``code`` is a stable, secret-free reason string."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _default_fsync_dir(path):
    if os.name != "posix":
        return
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_write(path, data, fsync_dir, *, expected_uid=None):
    parent = Path(path).parent
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = parent / ("." + Path(path).name + ".new")
    try:
        temp.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        raise CredentialsError("credentials-write-failed") from None
    fd = None
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | getattr(os, "O_NOFOLLOW", 0), 0o600)
        # Validate the WRITE descriptor itself (owner/mode exactly
        # as the next custody read will demand) before and after
        # the write: a renewed file whose descriptor already fails
        # the reader's custody contract is never replaced into
        # place, and no snapshot is ever built over it.
        _validate_custody_info(
            os.fstat(fd), expected_uid=expected_uid,
            require_mode=(os.name == "posix"))
        with os.fdopen(fd, "wb") as stream:
            fd = None
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            _validate_custody_info(
                os.fstat(stream.fileno()), expected_uid=expected_uid,
                require_mode=(os.name == "posix"))
        os.replace(temp, path)
        fsync_dir(str(parent))
    except CredentialsError:
        raise
    except OSError:
        raise CredentialsError("credentials-write-failed") from None
    finally:
        if fd is not None:
            os.close(fd)
        try:
            if os.path.lexists(temp):
                temp.unlink()
        except OSError:
            pass


def _absolute(value):
    return isinstance(value, str) and bool(value) and Path(value).is_absolute()


def validate_config(doc):
    """Validate one provisioned config document; return a normalized copy."""
    if type(doc) is not dict or not _REQUIRED <= set(doc) or not set(doc) <= _FIELDS:
        raise CredentialsError("invalid-provisioned-config")
    # Type-check ``role`` before the set-membership test: an
    # unhashable value (``role: []``) would raise TypeError from
    # ``in ROLES`` instead of the closed CredentialsError, and a
    # caller catching TypeError could fall back to another config.
    if doc.get("schema") != SCHEMA or type(doc.get("role")) is not str \
            or doc.get("role") not in ROLES:
        raise CredentialsError("invalid-provisioned-config")
    command = doc.get("signer_command")
    if (type(command) is not list or not command
            or not all(isinstance(item, str) and item for item in command)
            or not _absolute(command[0])):
        raise CredentialsError("invalid-provisioned-config")
    args = doc.get("signer_args", [])
    if type(args) is not list or not all(
            isinstance(item, str) for item in args):
        raise CredentialsError("invalid-provisioned-config")
    for item in command + args:
        for token in re.findall(r"\{([a-z_]+)\}", item):
            if token not in _PLACEHOLDERS:
                raise CredentialsError("invalid-provisioned-config")
    for name in ("certificate", "key", "trust_anchor", "credentials_file"):
        if not _absolute(doc.get(name)):
            raise CredentialsError("invalid-provisioned-config")
    profile = doc.get("profile_arn")
    if (not isinstance(profile, str) or not profile or len(profile) > 512
            or any(ch.isspace() for ch in profile)):
        raise CredentialsError("invalid-provisioned-config")
    ttl = doc.get("ttl_seconds", TTL_SECONDS)
    margin = doc.get("refresh_margin_seconds", REFRESH_MARGIN_SECONDS)
    if (type(ttl) is not int or ttl != TTL_SECONDS
            or type(margin) is not int or not 0 <= margin < ttl):
        raise CredentialsError("invalid-provisioned-config")
    region = doc.get("region", "us-east-1")
    if not isinstance(region, str) or _REGION.fullmatch(region) is None:
        raise CredentialsError("invalid-provisioned-config")
    # Optional provisioning pin: the exact uid that must own both the
    # managed credentials file and its sidecar (the service uid fixed
    # at provisioning: bakata-poller, bakata-executor, or 0 for the
    # root stage cache). Absent, POSIX custody falls back to the
    # service process's own effective uid -- which is that same
    # provisioned service uid inside its unit.
    owner_uid = doc.get("owner_uid")
    if owner_uid is not None and (type(owner_uid) is not int or isinstance(
            owner_uid, bool) or owner_uid < 0):
        raise CredentialsError("invalid-provisioned-config")
    clean = {"schema": SCHEMA, "role": doc["role"],
             "signer_command": list(command), "signer_args": list(args),
             "certificate": doc["certificate"], "key": doc["key"],
             "trust_anchor": doc["trust_anchor"], "profile_arn": profile,
             "credentials_file": doc["credentials_file"],
             "ttl_seconds": ttl, "refresh_margin_seconds": margin,
             "region": region, "owner_uid": owner_uid}
    return clean


def group_list_is_primary_only(primary_gid, groups):
    """True only when ``id -G <user>`` output is exactly the primary GID.

    Provisioning gate (runbook §2.3): for ``bakata-poller`` /
    ``bakata-executor`` the group list must contain *only* the user's
    primary group. ``getent passwd`` shows the primary GID but says
    nothing about supplementary membership, so it can never pass this
    gate alone. Accepts the raw ``id -G`` output (str/bytes) or an
    iterable of ints; duplicates, extras, a wrong single GID and
    empty/unparseable output all fail.
    """
    if type(primary_gid) is not int or isinstance(primary_gid, bool) \
            or primary_gid < 0:
        return False
    if isinstance(groups, bytes):
        try:
            groups = groups.decode("utf-8")
        except UnicodeError:
            return False
    if isinstance(groups, str):
        parts = groups.split()
        parsed = []
        for part in parts:
            if not part.isdigit():
                return False
            parsed.append(int(part))
        groups = parsed
    try:
        values = list(groups)
    except TypeError:
        return False
    return values == [primary_gid]


def _config_object_no_duplicates(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError("duplicate-json-key")
        row[key] = value
    return row


def _validate_config_info(info, *, expected_owner_uid=None,
                          expected_gid=None, expected_mode=None):
    """Descriptor custody for the signer config (opened once).

    Documented service custody (signer doc §1.6 / runbook §2.5): a
    regular, non-symlink file with the exact owner/group/mode of its
    service (``root:bakata-poller 0640``, ``root:bakata-executor
    0640`` or ``root:root 0600`` for stage). The service route pins
    that exact triple (see ``service_config_custody``): the
    effective-uid exception and the either-mode allowance exist only
    on the manual/test path (no pin), never on a service route. On
    POSIX a pinned mode must match exactly; unpinned, the mode must
    be one of the documented ``0600``/``0640``.
    """
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise CredentialsError("invalid-provisioned-config")
    if os.name == "posix":
        if expected_mode is not None:
            if stat.S_IMODE(info.st_mode) != expected_mode:
                raise CredentialsError("invalid-provisioned-config")
        elif stat.S_IMODE(info.st_mode) not in (0o600, 0o640):
            raise CredentialsError("invalid-provisioned-config")
        if expected_gid is not None and info.st_gid != expected_gid:
            raise CredentialsError("invalid-provisioned-config")
        if expected_owner_uid is not None:
            if info.st_uid != expected_owner_uid:
                raise CredentialsError("invalid-provisioned-config")
        elif expected_gid is None and expected_mode is None:
            # Manual/test exception only: a process-owned
            # (effective-uid) config is accepted offline. A service
            # route always pins uid+gid+mode, so it never lands here.
            allowed = {0}
            geteuid = getattr(os, "geteuid", None)
            if geteuid is not None:
                allowed.add(geteuid())
            if info.st_uid not in allowed:
                raise CredentialsError("invalid-provisioned-config")
    return info


# Documented signer-config custody per service (signer doc §1.6):
# service -> (owner uid, group name, mode, config ``role``).
# ``stage`` is the privileged root staging service: its config role
# is ``executor`` but its custody is ``root:root 0600``.
SERVICE_CONFIGS = {
    "poller": (0, "bakata-poller", 0o640, "poller"),
    "executor": (0, "bakata-executor", 0o640, "executor"),
    "stage": (0, "root", 0o600, "executor"),
}


def _service_group_gid(name):
    if os.name != "posix":
        # No uid/gid custody semantics off POSIX (the fstat checks
        # are skipped there, as before); the gid value is inert.
        return 0
    try:
        import grp
        return grp.getgrnam(name).gr_gid
    except Exception:
        raise CredentialsError("invalid-provisioned-config") from None


def service_config_custody(service):
    """Exact ``(uid, gid, mode)`` documented for one service config.

    Fails closed when the service group does not exist on this host:
    a service route can never fall back to the process owner's
    custody just because provisioning is missing.
    """
    entry = SERVICE_CONFIGS.get(service) if isinstance(
        service, str) else None
    if entry is None:
        raise CredentialsError("invalid-provisioned-config")
    owner_uid, group, mode, _role = entry
    return owner_uid, _service_group_gid(group), mode


def _config_custody_pin(*, service=None, config_custody=None,
                        expected_owner_uid=None):
    """Resolve one load's custody pin: ``(uid, gid, mode)`` or Nones.

    An explicit ``config_custody`` triple (the manual/test pin a
    caller passes for its own fixture custody) wins and is itself
    validated; otherwise a named ``service`` resolves its documented
    triple. Neither means the legacy manual path, which may still
    pin only the owner via ``expected_owner_uid``.
    """
    if config_custody is not None:
        if (type(config_custody) not in (tuple, list)
                or len(config_custody) != 3
                or any(type(v) is not int or isinstance(v, bool) or v < 0
                       for v in config_custody[:2])
                or type(config_custody[2]) is not int
                or (os.name == "posix"
                    and config_custody[2] not in (0o600, 0o640))):
            raise CredentialsError("invalid-provisioned-config")
        return tuple(config_custody)
    if service is not None:
        return service_config_custody(service)
    return expected_owner_uid, None, None


def load_config(path, *, expected_owner_uid=None, service=None,
                config_custody=None):
    """Open the signer config once and validate that descriptor.

    Single-descriptor read: ``O_NOFOLLOW`` where available, ``fstat``
    custody (type/mode/owner/group, bounded size) on the opened
    descriptor, bytes from that same descriptor -- no path-based
    re-open window. ``service`` (``poller``/``executor``/``stage``)
    pins the exact documented custody triple for that service and
    the config ``role`` that service must carry; the effective-uid
    exception is only for the unpinned manual/test path (or an
    explicit ``config_custody`` test pin).
    """
    pin_uid, pin_gid, pin_mode = _config_custody_pin(
        service=service, config_custody=config_custody,
        expected_owner_uid=expected_owner_uid)
    path = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    have_nofollow = hasattr(os, "O_NOFOLLOW")
    pre = None
    if have_nofollow:
        flags |= os.O_NOFOLLOW
    else:
        try:
            pre = os.lstat(path)
        except OSError:
            raise CredentialsError("invalid-provisioned-config") from None
        _validate_config_info(pre, expected_owner_uid=pin_uid,
                              expected_gid=pin_gid, expected_mode=pin_mode)
        if not 0 < pre.st_size <= MAX_CONFIG_BYTES:
            raise CredentialsError("invalid-provisioned-config")
    try:
        fd = os.open(path, flags)
    except OSError:
        raise CredentialsError("invalid-provisioned-config") from None
    try:
        info = os.fstat(fd)
        _validate_config_info(info, expected_owner_uid=pin_uid,
                              expected_gid=pin_gid, expected_mode=pin_mode)
        if not 0 < info.st_size <= MAX_CONFIG_BYTES:
            raise CredentialsError("invalid-provisioned-config")
        if pre is not None and (info.st_ino != pre.st_ino
                                or info.st_dev != pre.st_dev):
            raise CredentialsError("invalid-provisioned-config")
        chunks = []
        total = 0
        while total <= MAX_CONFIG_BYTES:
            chunk = os.read(fd, 8192)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        raw = b"".join(chunks)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    if not raw or len(raw) > MAX_CONFIG_BYTES:
        raise CredentialsError("invalid-provisioned-config")
    try:
        doc = json.loads(raw.decode("utf-8"),
                         object_pairs_hook=_config_object_no_duplicates)
    except (UnicodeError, ValueError):
        raise CredentialsError("invalid-provisioned-config") from None
    clean = validate_config(doc)
    if service is not None and clean["role"] != SERVICE_CONFIGS[service][3]:
        # The documented custody triple and the config role are one
        # service identity: a poller config under executor custody
        # (or vice versa) is not this service's config.
        raise CredentialsError("invalid-provisioned-config")
    return clean


def _argv(config):
    mapping = {"certificate": config["certificate"], "key": config["key"],
               "trust_anchor": config["trust_anchor"],
               "profile_arn": config["profile_arn"], "role": config["role"],
               "ttl_seconds": str(config["ttl_seconds"])}
    argv = []
    for item in config["signer_command"] + config["signer_args"]:
        for name, value in mapping.items():
            item = item.replace("{" + name + "}", value)
        if "{" in item or "}" in item:
            raise CredentialsError("invalid-provisioned-config")
        argv.append(item)
    return argv


def _parse_expiry(value):
    if type(value) in (int, float) and not isinstance(value, bool):
        try:
            return dt.datetime.fromtimestamp(value, dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            raise CredentialsError("signer-output-invalid") from None
    if isinstance(value, str):
        try:
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise CredentialsError("signer-output-invalid") from None
        if parsed.tzinfo is None:
            raise CredentialsError("signer-output-invalid")
        return parsed.astimezone(dt.timezone.utc)
    raise CredentialsError("signer-output-invalid")


def _field(row, *names):
    for name in names:
        if name in row:
            return row[name]
    return None


def parse_signer_output(raw, *, now, ttl_seconds, margin_seconds):
    """Validate signer JSON; return (access_key, secret, token, expiry)."""
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_SIGNER_BYTES:
        raise CredentialsError("signer-output-invalid")
    try:
        row = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise CredentialsError("signer-output-invalid") from None
    if type(row) is not dict:
        raise CredentialsError("signer-output-invalid")
    access = _field(row, "AccessKeyId", "access_key_id")
    secret = _field(row, "SecretAccessKey", "secret_access_key")
    token = _field(row, "SessionToken", "session_token")
    expiry = _parse_expiry(_field(row, "Expiration", "expiration",
                                   "expires_at"))
    for value in (access, secret, token):
        if (not isinstance(value, str) or not value.strip()
                or "\r" in value or "\n" in value):
            raise CredentialsError("signer-output-invalid")
    if expiry <= now + dt.timedelta(seconds=margin_seconds):
        raise CredentialsError("signer-output-expired")
    if expiry > now + dt.timedelta(seconds=ttl_seconds):
        raise CredentialsError("signer-output-invalid")
    return access, secret, token, expiry


def _default_runner(argv, timeout):
    # Sanitized child environment: no AWS_* variable (let alone a shared
    # credentials file or profile) ever reaches the signer. Only PATH and
    # the host-OS essentials a signer interpreter needs (SystemRoot on
    # Windows, locale on POSIX) are passed through.
    env = {"PATH": os.environ.get("PATH", "")}
    for name in ("SystemRoot", "windir", "WINDIR", "TEMP", "TMP", "LANG",
                 "LC_ALL"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    result = subprocess.run(
        argv, shell=False, stdin=subprocess.DEVNULL, capture_output=True,
        timeout=timeout, env=env, check=False)
    return result.returncode, result.stdout, result.stderr


def _meta_path(credentials_file):
    return Path(str(credentials_file) + ".metadata.json")


def _effective_owner_uid(config, expected_uid):
    if expected_uid is not None:
        return expected_uid
    return config.get("owner_uid")


_UID_SKIP = object()


def _validate_custody_info(info, *, expected_uid=None, require_mode=False):
    """Validate one stat result (lstat or fstat) for managed custody."""
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise CredentialsError("credentials-custody-invalid")
    if require_mode and stat.S_IMODE(info.st_mode) != 0o600:
        raise CredentialsError("credentials-custody-invalid")
    uid_expected = expected_uid
    if uid_expected is None and os.name == "posix":
        geteuid = getattr(os, "geteuid", None)
        uid_expected = geteuid() if geteuid is not None else None
    if uid_expected is not None and uid_expected is not _UID_SKIP \
            and info.st_uid != uid_expected:
        raise CredentialsError("credentials-custody-invalid")
    return info


def _read_custody_bytes(path, *, expected_uid=None, require_mode=None):
    """Open a managed file once and read it from that same descriptor.

    POSIX opens use ``O_NOFOLLOW`` so a symlink is never followed;
    ``fstat`` on the open descriptor (type, mode, owner) is checked
    and the bytes are read from the very descriptor that was checked
    -- there is no check-then-reopen window a substitution
    (symlink to a 0644 file) could win. Where ``O_NOFOLLOW`` is
    unavailable the path is lstat-validated first and the opened
    descriptor must still describe that same inode. A missing file
    is ``credentials-unavailable``; a present file with bad custody
    is ``credentials-custody-invalid``.
    """
    if require_mode is None:
        require_mode = os.name == "posix"
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    have_nofollow = hasattr(os, "O_NOFOLLOW")
    pre = None
    if have_nofollow:
        flags |= os.O_NOFOLLOW
    else:
        try:
            pre = os.lstat(path)
        except OSError:
            raise CredentialsError("credentials-unavailable") from None
        _validate_custody_info(pre, expected_uid=expected_uid,
                               require_mode=require_mode)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise CredentialsError("credentials-unavailable") from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise CredentialsError("credentials-custody-invalid") from None
        # Any other open failure of a present path (permission, a
        # swapped-in non-regular file, ...) fails closed the same
        # way a missing managed file does.
        try:
            os.lstat(path)
        except OSError:
            raise CredentialsError("credentials-unavailable") from None
        raise CredentialsError("credentials-custody-invalid") from None
    try:
        info = os.fstat(fd)
        _validate_custody_info(info, expected_uid=expected_uid,
                               require_mode=require_mode)
        if pre is not None and (getattr(info, "st_ino", None) != getattr(
                pre, "st_ino", None) or getattr(info, "st_dev", None)
                != getattr(pre, "st_dev", None)):
            raise CredentialsError("credentials-custody-invalid")
        chunks = []
        total = 0
        while total <= MAX_SIGNER_BYTES:
            chunk = os.read(fd, 8192)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _read_meta(path, *, expected_uid=None, now=None, ttl_seconds=None,
               _lstat=None):
    """Read the sidecar only after custody validation of the sidecar.

    The sidecar is opened once (``O_NOFOLLOW`` on POSIX), validated
    with ``fstat`` on that descriptor and read from it, so a swap
    after any path check (symlink to a 0644 file) is rejected. A
    missing sidecar is ``None`` (the caller refreshes or fails
    unavailable). A present sidecar with bad custody (symlink, mode
    other than exactly 0600 on POSIX, unexpected owner) raises
    ``credentials-custody-invalid``; an expiry outside ``(now,
    now + ttl]`` raises ``credentials-invalid`` -- a sidecar claiming
    a seven-day session is never trusted. Unparseable shape is
    ``None`` so ``ensure`` can refresh it from the signer, while
    ``read_managed_credentials`` treats ``None`` as unavailable.
    """
    if _lstat is not None:
        try:
            injected = _lstat(path)
        except OSError:
            return None
        _validate_custody_info(injected, expected_uid=expected_uid,
                               require_mode=True)
        # Injected-stat seam (tests): custody was judged on the
        # injected result; the actual read still goes through one
        # descriptor and never follows a symlink on POSIX.
        read_uid = _UID_SKIP
        read_require_mode = False
    else:
        read_uid = expected_uid
        read_require_mode = None
    if _lstat is None:
        # Path custody pre-check (defence in depth; the descriptor
        # read below re-validates by fstat, so a substitution after
        # this check is still rejected).
        try:
            _check_credentials_custody(path, expected_uid=expected_uid)
        except CredentialsError as exc:
            if exc.code == "credentials-unavailable":
                return None
            raise
    try:
        raw = _read_custody_bytes(path, expected_uid=read_uid,
                                  require_mode=read_require_mode)
    except CredentialsError as exc:
        if exc.code == "credentials-unavailable":
            return None
        raise
    try:
        row = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        return None
    if type(row) is not dict or set(row) != {
            "schema", "role", "access_key_id", "expires_at", "profile_arn",
            "generation"}:
        return None
    if row.get("schema") != META_SCHEMA or type(row.get("role")) is not str \
            or row.get("role") not in ROLES:
        return None
    try:
        expiry = _parse_expiry(row.get("expires_at"))
    except CredentialsError:
        return None
    if not isinstance(row.get("access_key_id"), str) or not row["access_key_id"]:
        return None
    generation = row.get("generation")
    if not isinstance(generation, str) or re.fullmatch(r"[0-9a-f]{64}",
                                                       generation) is None:
        return None
    if now is not None and ttl_seconds is not None:
        wall = now.astimezone(dt.timezone.utc)
        # An already-expired sidecar is returned as-is: ensure()
        # falls through to a signer refresh and
        # read_managed_credentials() answers credentials-expired.
        # An expiry beyond now+TTL is forged/long-lived and is
        # rejected outright in both callers.
        if expiry > wall + dt.timedelta(seconds=ttl_seconds):
            raise CredentialsError("credentials-invalid")
    return {"role": row["role"], "access_key_id": row["access_key_id"],
            "expires_at": expiry, "profile_arn": row.get("profile_arn"),
            "generation": generation}


def _check_credentials_custody(path, *, expected_uid=None, _lstat=None):
    """Require a regular, non-symlink ``0600`` file of the expected owner.

    On POSIX the mode must be *exactly* ``0600`` (``0700``, ``0640``,
    ``0644`` all fail) and the owner must be the expected provisioning
    uid for the service (explicit ``expected_uid`` / config
    ``owner_uid``, else the service process's effective uid, which is
    that provisioned uid inside its unit). With an injected
    ``_lstat`` the exact-mode and owner checks run on any platform so
    offline tests can exercise them honestly. Windows without
    injection has no mode/owner contract here, so only the
    regular-file shape is enforced (honest skip).
    """
    path = Path(path)
    try:
        info = (_lstat or os.lstat)(path)
    except OSError:
        raise CredentialsError("credentials-unavailable") from None
    return _validate_custody_info(
        info, expected_uid=expected_uid,
        require_mode=(os.name == "posix" or _lstat is not None))


def _read_ini_terna(path, *, expected_uid=None):
    """Parse the managed INI from one custody-validated descriptor."""
    raw = _read_custody_bytes(path, expected_uid=expected_uid)
    return _read_ini_terna_from_raw(raw)


def _read_ini_terna_from_raw(raw):
    if not raw or len(raw) > MAX_SIGNER_BYTES:
        raise CredentialsError("credentials-invalid")
    parser = configparser.RawConfigParser(strict=True)
    try:
        parser.read_string(raw.decode("utf-8"))
    except (UnicodeError, configparser.Error):
        raise CredentialsError("credentials-invalid") from None
    if parser.sections() != ["default"]:
        raise CredentialsError("credentials-invalid")
    section = parser["default"]
    values = {}
    for ini_name, field in (("aws_access_key_id", "access_key_id"),
                            ("aws_secret_access_key", "secret_access_key"),
                            ("aws_session_token", "session_token")):
        value = section.get(ini_name)
        if (value is None or not value.strip()
                or "\r" in value or "\n" in value):
            raise CredentialsError("credentials-invalid")
        values[field] = value
    region = section.get("region")
    if region is not None and (not region.strip() or "\r" in region
                                or "\n" in region):
        raise CredentialsError("credentials-invalid")
    values["region"] = region
    return values


def read_managed_credentials(config_or_path, *, role=None, now=None,
                             expected_uid=None, service=None,
                             config_custody=None):
    """Read back the managed file's terna after full custody validation.

    This is the *only* credential source the CLI may build sessions
    from when a provisioned config exists. Both files are validated
    at opening: the sidecar and the credentials file must each be
    regular, non-symlink, mode exactly 0600 (POSIX) and owned by the
    expected provisioning uid; the sidecar's ``generation`` (digest
    of the managed file bytes) must equal the file's digest and its
    access key must equal the file's, so a mixed-generation pair is
    never served; and the expiry must lie within ``(now, now + TTL]``
    -- a seven-day expiry is rejected, not trusted. Any failure
    raises :class:`CredentialsError` -- callers must not fall back to
    any default chain.
    """
    if isinstance(config_or_path, (str, Path)):
        config = load_config(config_or_path, service=service,
                             config_custody=config_custody)
    else:
        config = validate_config(config_or_path)
    if role is not None and role != config["role"]:
        raise CredentialsError("invalid-provisioned-config")
    wall = now or dt.datetime.now(dt.timezone.utc)
    if not isinstance(wall, dt.datetime) or wall.tzinfo is None:
        raise CredentialsError("invalid-provisioned-config")
    wall = wall.astimezone(dt.timezone.utc)
    owner_uid = _effective_owner_uid(config, expected_uid)
    cred_file = Path(config["credentials_file"])
    meta = _read_meta(_meta_path(cred_file), expected_uid=owner_uid,
                      now=wall, ttl_seconds=config["ttl_seconds"])
    if (meta is None or meta["role"] != config["role"]
            or meta["profile_arn"] != config["profile_arn"]):
        raise CredentialsError("credentials-unavailable")
    # Single-descriptor custody read: validated by fstat on the
    # opened file and read from that same descriptor (no reopen
    # window for a symlink/mode substitution to win). The path
    # pre-check is defence in depth only.
    _check_credentials_custody(cred_file, expected_uid=owner_uid)
    raw = _read_custody_bytes(cred_file, expected_uid=owner_uid)
    values = _read_ini_terna_from_raw(raw)
    if values["access_key_id"] != meta["access_key_id"]:
        raise CredentialsError("credentials-invalid")
    if hashlib.sha256(raw).hexdigest() != meta["generation"]:
        raise CredentialsError("credentials-invalid")
    if meta["expires_at"] <= wall:
        raise CredentialsError("credentials-expired")
    return {"role": config["role"], "profile_arn": config["profile_arn"],
            "credentials_file": config["credentials_file"],
            "access_key_id": values["access_key_id"],
            "secret_access_key": values["secret_access_key"],
            "session_token": values["session_token"],
            "region": values["region"],
            "generation": meta["generation"],
            "expires_at": meta["expires_at"]}


def ensure_credentials(config_or_path, *, role=None, now=None, runner=None,
                       timeout=SIGNER_TIMEOUT_SECONDS, fsync_dir=None,
                       expected_uid=None, service=None,
                       config_custody=None):
    """Ensure fresh credentials and return the validated in-process terna.

    The returned dict carries the secret values for the caller's
    explicit boto3 ``Session`` arguments only; it must never be
    printed. ``role`` is the caller's expected role (``poller`` for the
    signaler, ``executor`` for the executor/stage paths) and is
    enforced against the provisioned config before anything runs.

    Single snapshot: ``_ensure_with_snapshot`` returns the terna it
    already validated -- from the one custody-validated read of the
    managed pair on the still-fresh path, or built in-process from
    the signer output just written atomically on the renewal path --
    so the pair is never re-read here (a rotation landing between
    two reads can never pair a new terna with an old generation, nor
    keep a stale client for a same-(access-key, expiry) rotation:
    the generation digest differs whenever the secret bytes differ).
    The signer config is opened exactly once (single descriptor).
    """
    if isinstance(config_or_path, (str, Path)):
        loaded = load_config(config_or_path, service=service,
                             config_custody=config_custody)
    else:
        loaded = validate_config(config_or_path)
        if service is not None and (
                service not in SERVICE_CONFIGS
                or loaded["role"] != SERVICE_CONFIGS[service][3]):
            raise CredentialsError("invalid-provisioned-config")
    _meta, snapshot = _ensure_with_snapshot(
        loaded, role=role, now=now, runner=runner,
        timeout=timeout, fsync_dir=fsync_dir, expected_uid=expected_uid)
    return snapshot


def _revoke(config, fsync_dir):
    for path in (Path(config["credentials_file"]), _meta_path(config["credentials_file"])):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
    try:
        fsync_dir(str(Path(config["credentials_file"]).parent))
    except Exception:
        pass


def _metadata(config, access_key_id, expiry):
    return {"role": config["role"], "access_key_id": access_key_id,
            "expires_at": expiry.astimezone(dt.timezone.utc).isoformat(),
            "credentials_file": config["credentials_file"],
            "profile_arn": config["profile_arn"]}


def _ensure_with_snapshot(config_or_path, *, role=None, now=None,
                          runner=None,
                          timeout=SIGNER_TIMEOUT_SECONDS, fsync_dir=None,
                          expected_uid=None, service=None,
                          config_custody=None):
    """Ensure fresh credentials; return ``(metadata, terna snapshot)``.

    The snapshot is the one coherent validated terna for this call:
    on the still-fresh path it is built from the custody-validated
    pair bytes this function already read (no second read of either
    file); after a signer renewal it is built in-process from the
    signer output whose exact bytes were just written atomically
    (generation digest included), again with no re-read of the pair.
    """
    fsync_dir = fsync_dir or _default_fsync_dir
    runner = runner or _default_runner
    if isinstance(config_or_path, (str, Path)):
        config = load_config(config_or_path, service=service,
                             config_custody=config_custody)
    else:
        config = validate_config(config_or_path)
    if role is not None and role != config["role"]:
        raise CredentialsError("invalid-provisioned-config")
    now_injected = now is not None
    wall = now or dt.datetime.now(dt.timezone.utc)
    if not isinstance(wall, dt.datetime) or wall.tzinfo is None:
        raise CredentialsError("invalid-provisioned-config")
    wall = wall.astimezone(dt.timezone.utc)
    margin = dt.timedelta(seconds=config["refresh_margin_seconds"])
    cred_file = Path(config["credentials_file"])
    owner_uid = _effective_owner_uid(config, expected_uid)
    try:
        meta = _read_meta(_meta_path(cred_file), expected_uid=owner_uid,
                          now=wall, ttl_seconds=config["ttl_seconds"])
    except CredentialsError:
        # Bad sidecar custody or an out-of-TTL expiry: fail closed and
        # revoke the pair instead of serving or silently refreshing
        # over a custody violation.
        _revoke(config, fsync_dir)
        raise
    if (meta is not None and meta["role"] == config["role"]
            and meta["profile_arn"] == config["profile_arn"]
            and meta["expires_at"] - wall > margin):
        # Fail closed on bad custody or a mismatched/mixed-generation
        # terna instead of trusting the sidecar alone: a fresh-looking
        # sidecar next to a 0700/group-readable/foreign-owned
        # credentials file, one naming a different access key, or one
        # whose bytes do not digest to the sidecar generation, is
        # never served. The terna is read through one custody-
        # validated descriptor, so a symlink/mode substitution after
        # any path check is rejected the same way. A merely *missing*
        # credentials file falls through to the signer refresh below
        # (the pair is regenerated atomically); bad custody revokes.
        try:
            _check_credentials_custody(cred_file,
                                       expected_uid=owner_uid)
            raw = _read_custody_bytes(cred_file, expected_uid=owner_uid)
        except CredentialsError as exc:
            if exc.code == "credentials-unavailable":
                raw = None
            else:
                _revoke(config, fsync_dir)
                raise
        if raw is not None:
            try:
                values = _read_ini_terna_from_raw(raw)
                if values["access_key_id"] != meta["access_key_id"]:
                    raise CredentialsError("credentials-invalid")
                if hashlib.sha256(raw).hexdigest() != meta["generation"]:
                    raise CredentialsError("credentials-invalid")
            except CredentialsError:
                _revoke(config, fsync_dir)
                raise
            snapshot = {
                "role": config["role"],
                "profile_arn": config["profile_arn"],
                "credentials_file": config["credentials_file"],
                "access_key_id": values["access_key_id"],
                "secret_access_key": values["secret_access_key"],
                "session_token": values["session_token"],
                "region": values["region"],
                "generation": meta["generation"],
                "expires_at": meta["expires_at"]}
            return (_metadata(config, meta["access_key_id"],
                              meta["expires_at"]), snapshot)

    argv = _argv(config)
    if not Path(argv[0]).is_file():
        _revoke(config, fsync_dir)
        raise CredentialsError("signer-unavailable")
    try:
        returncode, stdout, _stderr = runner(argv, timeout)
    except Exception:
        _revoke(config, fsync_dir)
        raise CredentialsError("signer-unavailable") from None
    if returncode != 0:
        _revoke(config, fsync_dir)
        raise CredentialsError("signer-failed")
    if not now_injected:
        # B-2 (a): expiry is bounded by the provisioned TTL measured at
        # validation time. The signer issues its own 900 s session when
        # it runs, after the pre-invoke timestamp above, so with no
        # injected clock the validation instant is taken now (on signer
        # return); an injected ``now`` stays authoritative for tests.
        wall = dt.datetime.now(dt.timezone.utc)
    try:
        access, secret, token, expiry = parse_signer_output(
            stdout, now=wall, ttl_seconds=config["ttl_seconds"],
            margin_seconds=config["refresh_margin_seconds"])
    except CredentialsError:
        _revoke(config, fsync_dir)
        raise
    ini = ("[default]\n"
           "aws_access_key_id = %s\n"
           "aws_secret_access_key = %s\n"
           "aws_session_token = %s\n"
           "region = %s\n") % (access, secret, token, config["region"])
    # Generation: digest of the exact managed-file bytes. The sidecar
    # and the file are only ever served as the same generation; any
    # later edit to either half breaks the equality and fails closed.
    ini_bytes = ini.encode("utf-8")
    generation = hashlib.sha256(ini_bytes).hexdigest()
    meta_row = {"schema": META_SCHEMA, "role": config["role"],
                "access_key_id": access,
                "expires_at": expiry.astimezone(dt.timezone.utc).isoformat(),
                "profile_arn": config["profile_arn"],
                "generation": generation}
    try:
        # Both halves are written only through descriptors whose
        # owner/mode were validated in _atomic_write against the
        # same expected owner the next custody read will demand.
        _atomic_write(cred_file, ini_bytes, fsync_dir,
                      expected_uid=owner_uid)
        _atomic_write(_meta_path(cred_file),
                      json.dumps(meta_row, sort_keys=True,
                                 separators=(",", ":")).encode(),
                      fsync_dir, expected_uid=owner_uid)
        # The renewed snapshot is built from the SAME INI bytes
        # just written and descriptor-validated -- parsed back in
        # process, never by re-reading the pair -- and must carry
        # exactly the signer terna and the provisioned region.
        values = _read_ini_terna_from_raw(ini_bytes)
        if (values["access_key_id"] != access
                or values["secret_access_key"] != secret
                or values["session_token"] != token
                or values["region"] != config["region"]):
            raise CredentialsError("credentials-invalid")
    except CredentialsError:
        _revoke(config, fsync_dir)
        raise
    snapshot = {"role": config["role"],
                "profile_arn": config["profile_arn"],
                "credentials_file": config["credentials_file"],
                "access_key_id": values["access_key_id"],
                "secret_access_key": values["secret_access_key"],
                "session_token": values["session_token"],
                "region": values["region"],
                "generation": generation,
                "expires_at": expiry}
    return _metadata(config, access, expiry), snapshot


def ensure(config_or_path, *, role=None, now=None, runner=None,
           timeout=SIGNER_TIMEOUT_SECONDS, fsync_dir=None,
           expected_uid=None, service=None, config_custody=None):
    """Return fresh-credential metadata, invoking the signer when needed.

    ``config_or_path`` is a provisioned config path or an already-parsed
    document (validated identically). ``runner(argv, timeout)`` must
    return ``(returncode, stdout, stderr)``; the default runs the
    provisioned signer without a shell and with a sanitized environment.
    Raises :class:`CredentialsError` fail-closed; never falls back.
    The validated terna snapshot is discarded here (metadata only is
    this function's contract); ``ensure_credentials`` is the caller
    that consumes the single snapshot.
    """
    metadata, _snapshot = _ensure_with_snapshot(
        config_or_path, role=role, now=now, runner=runner,
        timeout=timeout, fsync_dir=fsync_dir, expected_uid=expected_uid,
        service=service, config_custody=config_custody)
    return metadata


def revoke(config_or_path, *, fsync_dir=None):
    """Remove the managed credential files for one provisioned config."""
    fsync_dir = fsync_dir or _default_fsync_dir
    if isinstance(config_or_path, (str, Path)):
        config = load_config(config_or_path)
    else:
        config = validate_config(config_or_path)
    _revoke(config, fsync_dir)
    return {"role": config["role"], "revoked": True,
            "credentials_file": config["credentials_file"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("ensure", "revoke"):
        sub = commands.add_parser(name)
        sub.add_argument("--config", required=True)
        sub.add_argument("--role", default=None)
    args = parser.parse_args(argv)
    try:
        if args.command == "ensure":
            row = ensure(args.config, role=args.role)
        else:
            row = revoke(args.config)
    except CredentialsError as exc:
        print(json.dumps({"error": exc.code}, sort_keys=True))
        return 1
    print(json.dumps(row, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Verified admission from the clean-host boot installation receipt.

The receipt binds the reviewed boot release, its units, the historical-stop
drop-in and the Docker dependency links. Container names and IDs are audit
evidence, never durable identity.
"""
from pathlib import Path
import hashlib
import json
import os
import re
import stat

ROOT = Path("/var/lib/bakata-research/boot-install")
RECEIPT = ROOT/"accepted.json"
JOURNAL = ROOT/"transaction.json"
UNITS = Path("/etc/systemd/system")
RELEASE_ROOT = Path("/opt/bakata/research-boot/releases")
RECEIPT_SCHEMA = "bakata-boot-install-accepted-v1"
JOURNAL_SCHEMA = "bakata-boot-install-journal-v1"
PASS = "PRODUCTION_PERMANENT_GUARDS_INSTALL_PASS"
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
UNIT_NAMES = ("bakata-guarded-boot-stop.service", "bakata-live-egress-stop.service",
              "bakata-guarded-boot-recovery.service")
RECEIPT_FIELDS = ("schema", "state", "commit", "package_sha256", "release", "units",
                  "dropin", "links", "docker", "commerce")
DROPIN = UNITS/"bakata-guarded-boot-stop.service.d"/"10-historical-stop.conf"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _trusted(path, mode=0o600, limit=2*1024*1024):
    path = Path(path)
    try:
        info = path.lstat()
    except OSError as error:
        raise ValueError("Untrusted boot admission file") from error
    if (path.is_symlink() or path.resolve() != path or not path.is_file()
            or info.st_uid != 0 or info.st_gid != 0 or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != mode or not 0 < info.st_size <= limit):
        raise ValueError("Untrusted boot admission file")
    return path.read_bytes()


def read_receipt(path=RECEIPT, units=UNITS):
    value = json.loads(_trusted(path))
    if (not isinstance(value, dict) or set(value) != set(RECEIPT_FIELDS)
            or value.get("schema") != RECEIPT_SCHEMA or value.get("state") != PASS
            or not isinstance(value.get("commit"), str) or SHA.fullmatch(value["commit"]) is None
            or not isinstance(value.get("package_sha256"), str)
            or DIGEST.fullmatch(value["package_sha256"]) is None
            or not isinstance(value.get("release"), str)
            or not isinstance(value.get("units"), dict)
            or set(value["units"]) != set(UNIT_NAMES)
            or any(not isinstance(digest, str) or DIGEST.fullmatch(digest) is None
                   for digest in value["units"].values())
            or not isinstance(value.get("dropin"), str) or DIGEST.fullmatch(value["dropin"]) is None
            or not isinstance(value.get("links"), dict)
            or any(not isinstance(key, str) or not key.startswith(str(units))
                   or not isinstance(target, str) or not target.startswith(str(units))
                   for key, target in value["links"].items())
            or not isinstance(value.get("docker"), dict)
            or not isinstance(value.get("commerce"), dict)):
        raise ValueError("Unexpected boot admission receipt")
    return value


def read_journal(path=JOURNAL):
    value = json.loads(_trusted(path))
    if (not isinstance(value, dict) or value.get("schema") != JOURNAL_SCHEMA
            or not isinstance(value.get("admission"), dict)
            or not isinstance(value.get("release"), str)
            or not isinstance(value.get("candidate"), dict)
            or not isinstance(value["candidate"].get("release"), dict)
            or not isinstance(value["candidate"].get("units"), dict)
            or not isinstance(value["candidate"].get("dropin"), str)):
        raise ValueError("Unexpected boot installation journal")
    return value


def _bound(receipt, journal):
    if (journal["admission"].get("commit") != receipt["commit"]
            or journal["admission"].get("package_sha256") != receipt["package_sha256"]
            or journal["release"] != receipt["release"]
            or journal["candidate"]["units"] != receipt["units"]
            or journal["candidate"]["dropin"] != receipt["dropin"]):
        raise ValueError("Boot receipt and journal differ")


def _release(release, candidate):
    release = Path(release)
    if (not release.is_absolute() or release.is_symlink() or not release.is_dir()
            or release.resolve() != release):
        raise ValueError("Invalid boot release directory")
    found = {}
    for base, dirs, files in os.walk(release):
        for name in dirs:
            path = Path(base)/name
            info = path.lstat()
            if path.is_symlink() or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o555:
                raise ValueError("Boot release directory drift")
        for name in files:
            path = Path(base)/name
            info = path.lstat()
            if (path.is_symlink() or info.st_uid != 0 or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o400):
                raise ValueError("Boot release file drift")
            found[path.relative_to(release).as_posix()] = sha(path.read_bytes())
    if found != candidate:
        raise ValueError("Boot release contents differ from the reviewed package")


def _units(units, receipt):
    units = Path(units)
    for name, digest in receipt["units"].items():
        if sha(_trusted(units/name, 0o644)) != digest:
            raise ValueError("Boot unit differs from the receipt")
    if sha(_trusted(units/"bakata-guarded-boot-stop.service.d"/"10-historical-stop.conf",
                    0o644)) != receipt["dropin"]:
        raise ValueError("Historical-stop drop-in differs from the receipt")


def _links(receipt):
    for path, target in receipt["links"].items():
        link = Path(path)
        if not link.is_symlink() or os.readlink(link) != target or not Path(target).is_file():
            raise ValueError("Boot enablement link drift")


def verify(receipt_path=RECEIPT, journal_path=JOURNAL, units=UNITS,
           release_root=RELEASE_ROOT):
    """Verify the receipt, its journal binding, release, units and links."""
    receipt = read_receipt(receipt_path, units=units)
    journal = read_journal(journal_path)
    _bound(receipt, journal)
    if Path(receipt["release"]) != Path(release_root)/receipt["commit"]:
        raise ValueError("Boot release path mismatch")
    _release(receipt["release"], journal["candidate"]["release"])
    _units(units, receipt)
    _links(receipt)
    return receipt

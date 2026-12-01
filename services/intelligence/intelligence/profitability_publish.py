"""One-shot local publication of a linked profitability dossier projection.

Reads two private archives read-only, revalidates the dossier through
``linked_review.get_dossier`` and atomically replaces a minimized projection that
WordPress mounts read-only. No supplier traffic, approval or WooCommerce write.
The last good projection is preserved on any error; WordPress treats it as
stale after its own freshness window, so failures close rather than linger.
"""
from contextlib import closing
from datetime import datetime, timezone
import argparse
import fcntl
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat

from .dropify_catalog import unique
from .linked_review import get_dossier
from .storage import encode

NAME = "profitability.json"
MAX_BYTES = 32768  # Mirrors ProfitabilitySnapshot::MAX_BYTES.


def _regular(fd: int) -> os.stat_result:
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.geteuid() or info.st_mode & 0o027):
        raise ValueError("Unsafe profitability projection file")
    return info


def publish_dossier(bridge: sqlite3.Connection, commercial: sqlite3.Connection,
                    link_id: str, directory: Path, *, now: datetime | None = None) -> dict:
    """Write a complete revalidated dossier atomically; never roll back capture or scope."""
    directory = Path(directory)
    if not directory.is_absolute():
        raise ValueError("Absolute publication directory required")
    now = now or datetime.now(timezone.utc)
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    lock = None
    temporary = None
    try:
        info = os.fstat(dfd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o027:
            raise ValueError("Unsafe profitability publication directory")
        lock = os.open(".publish.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW |
                       os.O_NONBLOCK | os.O_CLOEXEC, 0o600, dir_fd=dfd)
        _regular(lock)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        dossier = get_dossier(bridge, commercial, link_id, now=now)
        raw = encode(dossier).encode("utf-8")
        if not 0 < len(raw) <= MAX_BYTES:
            raise ValueError("Profitability projection exceeds contract size")
        catalog = dossier["catalog"]
        try:
            previous_fd = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                                  dir_fd=dfd)
        except FileNotFoundError:
            previous_fd = None
        if previous_fd is not None:
            with os.fdopen(previous_fd, "rb") as previous_file:
                previous_info = _regular(previous_file.fileno())
                if not 0 < previous_info.st_size <= MAX_BYTES:
                    raise ValueError("Invalid previous profitability projection size")
                previous = json.loads(previous_file.read(MAX_BYTES + 1), object_pairs_hook=unique)
            prior = previous["catalog"]
            if prior["store_id"] != catalog["store_id"]:
                raise ValueError("Profitability publication cannot change store scope")
            if datetime.fromisoformat(prior["captured_at"]) > datetime.fromisoformat(catalog["captured_at"]):
                raise ValueError("Profitability publication would roll back capture time")
            if datetime.fromisoformat(previous["as_of"]) > datetime.fromisoformat(dossier["as_of"]):
                raise ValueError("Profitability publication would roll back evaluation time")
            if previous == dossier:
                return {"status": "unchanged", "link_id": dossier["link"]["id"]}

        temporary = ".profitability-" + secrets.token_hex(16)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW |
                     os.O_CLOEXEC, 0o600, dir_fd=dfd)
        with os.fdopen(fd, "wb") as target:
            target.write(raw)
            target.flush()
            os.fchmod(target.fileno(), 0o640)
            os.fsync(target.fileno())
        os.replace(temporary, NAME, src_dir_fd=dfd, dst_dir_fd=dfd)
        temporary = None
        os.fsync(dfd)
        return {"status": "published", "link_id": dossier["link"]["id"]}
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary, dir_fd=dfd)
            except FileNotFoundError:
                pass
        if lock is not None:
            os.close(lock)
        os.close(dfd)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path, help="Private Dropify bridge archive")
    parser.add_argument("--commercial", required=True, type=Path, help="Private commercial archive")
    parser.add_argument("--link-id", required=True)
    parser.add_argument("--directory", required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if not args.db.is_file() or not args.commercial.is_file() or args.db.samefile(args.commercial):
            raise ValueError("Two existing distinct private archives are required")
        directory = args.directory.resolve(strict=True)
        databases = (args.db.resolve(strict=True), args.commercial.resolve(strict=True))
        for database in databases:
            if directory == database.parent or directory in database.parents:
                raise ValueError("Private archives must remain outside publication directory")
        with closing(sqlite3.connect(databases[0].as_uri() + "?mode=ro", uri=True, timeout=5)) as bridge, \
                closing(sqlite3.connect(databases[1].as_uri() + "?mode=ro", uri=True, timeout=5)) as commercial:
            result = publish_dossier(bridge, commercial, args.link_id, directory)
        print(json.dumps(result, separators=(",", ":")))
    except Exception:
        parser.exit(1, "Profitability publication blocked; inspect archives, link freshness and permissions.\n")


if __name__ == "__main__":
    main()

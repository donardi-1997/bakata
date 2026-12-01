"""One-shot local publication of the first alert-ledger dashboard page.

Opens the private ledger read-only, exports the newest page through
``alert_dashboard.export`` and atomically replaces a minimized projection that
WordPress mounts read-only. The page may not cover the whole ledger: the
projection keeps ``next_after`` so the panel declares partial coverage instead
of presenting page counts as totals. No delivery, notification or Woo write.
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

from .alert_dashboard import MAX_BYTES, export
from .dropify_catalog import unique

NAME = "alert-dashboard.json"
SCOPE = ("archive_ref", "store_id", "price_threshold_bps")


def _regular(fd: int) -> os.stat_result:
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.geteuid() or info.st_mode & 0o027):
        raise ValueError("Unsafe alert projection file")
    return info


def publish_page(db: sqlite3.Connection, directory: Path, *, archive_ref: str, threshold: int,
                 store: str, now: datetime | None = None) -> dict:
    """Write the first page atomically; never change scope or roll back export time."""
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
            raise ValueError("Unsafe alert publication directory")
        lock = os.open(".publish.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW |
                       os.O_NONBLOCK | os.O_CLOEXEC, 0o600, dir_fd=dfd)
        _regular(lock)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        raw = export(db, archive_ref=archive_ref, threshold=threshold, store=store, now=now).encode("utf-8")
        output = json.loads(raw, object_pairs_hook=unique)
        try:
            previous_fd = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                                  dir_fd=dfd)
        except FileNotFoundError:
            previous_fd = None
        if previous_fd is not None:
            with os.fdopen(previous_fd, "rb") as previous_file:
                previous_info = _regular(previous_file.fileno())
                if not 0 < previous_info.st_size <= MAX_BYTES:
                    raise ValueError("Invalid previous alert projection size")
                previous = json.loads(previous_file.read(MAX_BYTES + 1), object_pairs_hook=unique)
            if any(previous[key] != output[key] for key in SCOPE):
                raise ValueError("Alert publication cannot change ledger scope")
            if datetime.fromisoformat(previous["exported_at"]) > datetime.fromisoformat(output["exported_at"]):
                raise ValueError("Alert publication would roll back export time")
            if previous == output:
                return {"status": "unchanged", "rows": len(output["rows"]),
                        "complete": output["next_after"] is None}

        temporary = ".alert-dashboard-" + secrets.token_hex(16)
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
        return {"status": "published", "rows": len(output["rows"]), "complete": output["next_after"] is None}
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
    parser.add_argument("--ledger", required=True, type=Path)
    parser.add_argument("--archive-ref", required=True)
    parser.add_argument("--price-threshold-bps", required=True, type=int)
    parser.add_argument("--store", required=True)
    parser.add_argument("--directory", required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if not args.ledger.is_file() or args.ledger.is_symlink():
            raise ValueError("Existing private alert ledger required")
        directory = args.directory.resolve(strict=True)
        ledger = args.ledger.resolve(strict=True)
        if directory == ledger.parent or directory in ledger.parents:
            raise ValueError("Private ledger must remain outside publication directory")
        with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            result = publish_page(db, directory, archive_ref=args.archive_ref,
                                  threshold=args.price_threshold_bps, store=args.store)
        print(json.dumps(result, separators=(",", ":")))
    except Exception:
        parser.exit(1, "Alert publication blocked; inspect ledger scope and permissions.\n")


if __name__ == "__main__":
    main()

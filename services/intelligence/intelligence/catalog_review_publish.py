"""One-shot local publication of an archived catalog review projection."""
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

from .catalog_review import export_page
from .dropify_catalog import MAX_BYTES, unique

NAME = "catalog-review.json"


def _regular(fd: int) -> os.stat_result:
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
        or info.st_uid != os.geteuid() or info.st_mode & 0o027):
        raise ValueError("Unsafe catalog projection file")
    return info


def publish_page(db: sqlite3.Connection, page_sha256: str, directory: Path) -> dict:
    """Write a complete validated export atomically; preserve last good view on error."""
    directory = Path(directory)
    if not directory.is_absolute():
        raise ValueError("Absolute publication directory required")
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    lock = None
    temporary = None
    try:
        info = os.fstat(dfd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o027:
            raise ValueError("Unsafe catalog publication directory")
        lock = os.open(".publish.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW |
                       os.O_NONBLOCK | os.O_CLOEXEC, 0o600, dir_fd=dfd)
        _regular(lock)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        raw = export_page(db, page_sha256, now=datetime.now(timezone.utc))
        output = json.loads(raw, object_pairs_hook=unique)
        captured_at = output["snapshot"]["captured_at"]
        try:
            previous_fd = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                                  dir_fd=dfd)
        except FileNotFoundError:
            previous_fd = None
        if previous_fd is not None:
            with os.fdopen(previous_fd, "rb") as previous_file:
                previous_info = _regular(previous_file.fileno())
                if not 0 < previous_info.st_size <= MAX_BYTES:
                    raise ValueError("Invalid previous catalog projection size")
                previous = json.loads(previous_file.read(MAX_BYTES + 1), object_pairs_hook=unique)
            prior_snapshot = previous["snapshot"]
            if prior_snapshot["store_id"] != output["snapshot"]["store_id"]:
                raise ValueError("Catalog publication cannot change store scope")
            if prior_snapshot["captured_at"] > captured_at:
                raise ValueError("Catalog publication would roll back capture time")
            if previous == output:
                return {"status": "unchanged", "source_page_sha256": page_sha256}

        temporary = ".catalog-review-" + secrets.token_hex(16)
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
        return {"status": "published", "source_page_sha256": page_sha256}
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
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--page-sha256", required=True)
    parser.add_argument("--directory", required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if not args.db.is_file():
            raise ValueError("An existing private archive is required")
        directory = args.directory.resolve(strict=True)
        database = args.db.resolve(strict=True)
        if directory == database.parent or directory in database.parents:
            raise ValueError("Private archive must remain outside publication directory")
        uri = database.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
            result = publish_page(db, args.page_sha256, directory)
        print(json.dumps(result, separators=(",", ":")))
    except Exception:
        parser.exit(1, "Catalog publication blocked; inspect private archive and permissions.\n")


if __name__ == "__main__":
    main()

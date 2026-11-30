"""Opt-in private portfolio publication, Linux local filesystem, no network."""
import argparse
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import secrets

from .experiment_ledger import ExperimentLedger, canonical, digest
from .marketing_attribution import _object, _constant
from .marketing_portfolio import report, MAX_BYTES, MAX_EXPERIMENTS
from .marketing_review_store import ReviewStore, _private_directory
from .operational_publish import regular
from .references import ref

NAME = "portfolio.json"


def _prior(raw, result):
    old = json.loads(raw, object_pairs_hook=_object, parse_constant=_constant)
    sha = old.pop("portfolio_sha256")
    if (sha != digest(canonical(old)) or old["schema"] != result["schema"]
            or old["archive_ref"] != result["archive_ref"]
            or old["ledger_revision"] > result["ledger_revision"]
            or old["as_of"] > result["as_of"]
            or (old["ledger_revision"] == result["ledger_revision"]
                and old["ledger_head_sha256"] != result["ledger_head_sha256"])):
        raise ValueError("Portfolio rollback or invalid prior view")
    previous = {r["experiment_ref"]:r for r in old["experiments"]}
    if set(previous) != {r["experiment_ref"] for r in result["experiments"]}:
        raise ValueError("Portfolio selection change requires reviewed reset")
    for row in result["experiments"]:
        prior = previous[row["experiment_ref"]]
        if (prior["review_revision"] > row["review_revision"]
                or (prior["review_revision"] == row["review_revision"]
                    and prior["review_head_sha256"] != row["review_head_sha256"])):
            raise ValueError("Portfolio review rollback")


def publish(ledger, stores, directory):
    directory = Path(directory)
    if not directory.is_absolute() or directory.is_symlink():
        raise ValueError("Absolute non-linked view directory required")
    directory = directory.resolve(strict=True)
    if not isinstance(ledger, ExperimentLedger) or type(stores) not in (list, tuple):
        raise ValueError("Trusted sources required")
    if not 1 <= len(stores) <= MAX_EXPERIMENTS or any(not isinstance(s, ReviewStore) for s in stores):
        raise ValueError("Invalid review stores")
    paths = [Path(ledger.db.execute("PRAGMA database_list").fetchone()[2])]
    paths.extend(s.path for s in stores)
    for source in paths:
        source = source.resolve(strict=True)
        if source == directory or directory in source.parents:
            raise ValueError("Private source must not be mounted")
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    lock = tmp = None
    try:
        s = os.fstat(fd)
        if s.st_uid != os.geteuid() or s.st_mode & 0o027:
            raise ValueError("Unsafe portfolio view directory")
        lock = os.open(".portfolio.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW |
                       os.O_NONBLOCK | os.O_CLOEXEC, 0o600, dir_fd=fd)
        regular(lock)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = report(ledger, stores)
        raw = canonical(result).encode("ascii")
        try:
            prior = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK |
                            os.O_CLOEXEC, dir_fd=fd)
        except FileNotFoundError:
            prior = None
        if prior is not None:
            with os.fdopen(prior, "rb") as stream:
                st = regular(stream.fileno())
                if not 0 < st.st_size <= MAX_BYTES:
                    raise ValueError("Invalid prior size")
                old = stream.read(MAX_BYTES+1)
                if len(old) != st.st_size:
                    raise ValueError("Invalid prior read")
                _prior(old, result)
        tmp = ".portfolio-" + secrets.token_hex(16)
        out = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW |
                      os.O_CLOEXEC, 0o600, dir_fd=fd)
        with os.fdopen(out, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fchmod(stream.fileno(), 0o640)
            os.fsync(stream.fileno())
        os.replace(tmp, NAME, src_dir_fd=fd, dst_dir_fd=fd)
        tmp = None
        os.fsync(fd)
        return {"status":"published","experiment_count":result["experiment_count"],
                "ledger_revision":result["ledger_revision"]}
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp, dir_fd=fd)
            except FileNotFoundError:
                pass
        if lock is not None:
            os.close(lock)
        os.close(fd)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ledger", required=True, type=Path)
    p.add_argument("--archive-ref", required=True)
    p.add_argument("--reviews-directory", required=True, type=Path)
    p.add_argument("--experiments", required=True, help="Comma-separated approved experiment refs")
    p.add_argument("--directory", required=True, type=Path)
    args = p.parse_args()
    os.umask(0o077)
    try:
        refs = [ref(x) for x in args.experiments.split(",")]
        if not 1 <= len(refs) <= MAX_EXPERIMENTS or len(set(refs)) != len(refs):
            raise ValueError("Invalid selection")
        _private_directory(args.reviews_directory)
        with ExitStack() as stack:
            from contextlib import closing
            ledger = stack.enter_context(closing(ExperimentLedger(args.ledger, archive_ref=args.archive_ref)))
            stores = [stack.enter_context(closing(ReviewStore(
                args.reviews_directory / ("review-" + eid + ".sqlite"),
                archive_ref=args.archive_ref, experiment_ref=eid))) for eid in refs]
            print(canonical(publish(ledger, stores, args.directory)))
    except Exception:
        p.exit(1, "Marketing portfolio publication blocked. Inspect private configuration.\n")


if __name__ == "__main__":
    main()

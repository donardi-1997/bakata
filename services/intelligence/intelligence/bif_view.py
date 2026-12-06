"""BIF-09A: bounded administrative projection from verified synthetic ledger."""
import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import secrets
import time

from .bif_ledger import FunnelLedger
from .bif_integration import MAX_AGE, review_bundle
from .operational_publish import regular
from .storage import encode

NAME = "funnel.json"
MAX_BYTES = 128 * 1024


def project(ledger, run_id, *, now):
    bundle = review_bundle(ledger, run_id, now=now)
    if bundle["stale"]:
        raise ValueError("Stale funnel snapshot")
    frozen, report = ledger.completed_plan(run_id)
    by_id = {r["candidate_id"]: r for r in report["results"]}
    candidates = {r.candidate_id: r for page in frozen.pages for r in page}
    decisions = {d.candidate_id: d for result in frozen.filters for d in result.decisions}
    rows = []
    for rank, row in enumerate(bundle["rows"], start=1):
        ident = row["candidate_id"]
        result = by_id[ident]
        candidate = candidates[ident]
        decision = decisions.get(ident)
        if (decision is None or decision.state != "shortlisted"
                or decision.reasons != ("research-budget-selected",)
                or decision.source_digest != candidate.source_digest
                or decision.page_sha256 != candidate.page_sha256
                or decision.stock_reported != candidate.stock_reported
                or decision.evidence_flags != candidate.quality_flags):
            raise ValueError("Shortlist provenance mismatch")
        median = result["scenarios"]["median"] if result["scenarios"] else None
        title = candidate.title
        if not isinstance(title, str) or not title.strip() or len(title) > 300 or any(ord(c)<32 for c in title):
            raise ValueError("Invalid title")
        rows.append(dict(research_rank=rank, product_ref=row["product_ref"], title=title,
                         stock_reported=candidate.stock_reported,
                         observed_at=candidate.last_seen,
                         selection_reasons=list(decision.reasons),
                         quality_flags=list(decision.evidence_flags),
                         source_digest=candidate.source_digest,
                         page_sha256=candidate.page_sha256,
                         market_fixture_digest=result["market_fixture_digest"],
                         cost_digest=result["cost_digest"],
                         market_status=row["market_status"], action="hold",
                         blockers=sorted(set(row["blockers"])),
                         screening=row["screening"],
                         min_price_minor=result["min_viable_price_minor"],
                         price_minor=median["price_minor"] if median else None,
                         contribution_minor=median["contribution_minor"] if median else None,
                         cpa_minor=median["max_cpa_minor"] if median else None,
                         roas=median["breakeven_roas"] if median else None))
    return dict(schema="bakata-bif-view-v2", mode="synthetic", run_id=run_id,
                report_digest=report["report_digest"], as_of=frozen.as_of,
                published_at=now, scanned=report["scanned"], counts=report["counts"],
                budget=report["research_budget"], truncated=report["truncated"],
                coverage_verified=False, commercial_authorized=False,
                provider_queries=0, rows=rows)


def publish(ledger, run_id, directory, *, now):
    directory = Path(directory)
    if not directory.is_absolute():
        raise ValueError("Absolute view directory required")
    fd = os.open(directory, os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    lock = tmp = None
    try:
        s = os.fstat(fd)
        if s.st_uid != os.geteuid() or s.st_mode & 0o027:
            raise ValueError("Unsafe view directory")
        lock = os.open(".publish.lock", os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,
                       0o600, dir_fd=fd)
        regular(lock)
        fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
        view = project(ledger, run_id, now=now)
        raw = encode(view).encode("utf-8")
        if not 0 < len(raw) <= MAX_BYTES:
            raise ValueError("Projection size exceeded")
        try:
            prior = os.open(NAME, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK, dir_fd=fd)
        except FileNotFoundError:
            prior = None
        if prior is not None:
            with os.fdopen(prior, "rb") as stream:
                st = regular(stream.fileno())
                if not 0 < st.st_size <= MAX_BYTES:
                    raise ValueError("Invalid previous projection")
                old = json.loads(stream.read(MAX_BYTES+1))
            legacy_upgrade = (old.get("schema") == "bakata-bif-view-v1"
                              and view["schema"] == "bakata-bif-view-v2")
            if ((old.get("schema") != view["schema"] and not legacy_upgrade)
                    or old.get("schema") not in ("bakata-bif-view-v1", "bakata-bif-view-v2")
                    or old["as_of"] > view["as_of"]
                    or old["published_at"] > now or (old["as_of"] == view["as_of"]
                    and old["run_id"] != run_id)):
                raise ValueError("Projection rollback or snapshot conflict")
        tmp = ".view-" + secrets.token_hex(16)
        out = os.open(tmp, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW, 0o600, dir_fd=fd)
        with os.fdopen(out, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fchmod(stream.fileno(), 0o640)
            os.fsync(stream.fileno())
        os.replace(tmp, NAME, src_dir_fd=fd, dst_dir_fd=fd)
        tmp = None
        os.fsync(fd)
        return view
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
    p.add_argument("--run-id", required=True)
    p.add_argument("--directory", required=True, type=Path)
    args = p.parse_args()
    os.umask(0o077)
    try:
        directory = args.directory.resolve(strict=True)
        source = args.ledger.resolve(strict=True)
        if directory == source or directory in source.parents:
            raise ValueError("Private ledger must not be mounted")
        with closing(FunnelLedger(args.ledger)) as ledger:
            publish(ledger, args.run_id, args.directory, now=int(time.time()))
        print("BIF fixture projection published")
    except Exception:
        p.exit(1, "BIF publication blocked; inspect private inputs and freshness.\n")


if __name__ == "__main__":
    main()

"""Human review of queued market pairs through the existing equivalence flow.

``approve`` never decides by itself: it builds ReviewedAttributes from the
reviewer's explicit evidence (candidate side) and the attributes observed in the
public response (listing side), then calls ``CommercialStore.record_equivalence``,
which runs ``matching.compare`` and ``approve_pair``. A title-only similarity is
rejected there; GTIN or brand+model evidence and explicit variant equivalence
are required.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import re
import sqlite3

from .market_ingest import utc_now
from .market_store import open_store
from .normalization import ReviewedAttributes
from .storage import CommercialStore


def pending(db) -> list[dict]:
    rows = db.execute("""SELECT candidate_id, source, external_id, market_state, score, listing_brand, listing_gtin,
        evidence_ref, queued_run FROM review_queue WHERE status='pending' ORDER BY score DESC, candidate_id""").fetchall()
    keys = ("candidate_id", "source", "external_id", "market_state", "score", "listing_brand", "listing_gtin",
            "evidence_ref", "queued_run")
    return [dict(zip(keys, r)) for r in rows]


def approve(db, store: CommercialStore, *, candidate_id: str, source: str, external_id: str, actor_ref: str,
            review_ref: str, candidate_evidence_ref: str, candidate_gtin: str | None = None,
            candidate_brand: str | None = None, candidate_model: str | None = None,
            listing_model: str | None = None, variants_confirmed: bool = False) -> str:
    row = db.execute("""SELECT candidate_key, listing_key, listing_brand, listing_gtin, evidence_ref, status
        FROM review_queue WHERE candidate_id=? AND source=? AND external_id=?""",
                     (candidate_id, source, external_id)).fetchone()
    if row is None:
        raise ValueError("Pair is not in the review queue")
    candidate_key, listing_key = tuple(json.loads(row[0])), tuple(json.loads(row[1]))
    if row[5] == "approved":
        raise ValueError("Pair already approved")
    left = ReviewedAttributes(candidate_key, candidate_evidence_ref, brand=candidate_brand, model=candidate_model,
                              gtin=candidate_gtin)
    # Listing attributes come from the public response; the model, if any, is the reviewer's reading of that page.
    right = ReviewedAttributes(listing_key, row[4], brand=row[2], model=listing_model, gtin=row[3])
    review_id = re.sub(r"[^A-Za-z0-9._-]", "-", f"eq-{candidate_id}-{source}-{external_id}")[:128]
    now = utc_now()
    store.record_equivalence(review_id, candidate_key, listing_key, left, right, actor_ref=actor_ref,
                             review_ref=review_ref, reviewed_at=now, now=now,
                             variant_equivalence_confirmed=variants_confirmed)
    with db:
        db.execute("""UPDATE review_queue SET status='approved', review_id=?
            WHERE candidate_id=? AND source=? AND external_id=? AND status='pending'""",
                   (review_id, candidate_id, source, external_id))
    return review_id


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="Market archive")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    a = sub.add_parser("approve")
    a.add_argument("--commercial-db", required=True)
    for name in ("candidate", "source", "external-id", "actor-ref", "review-ref", "candidate-evidence-ref"):
        a.add_argument("--" + name, required=True)
    for name in ("candidate-gtin", "candidate-brand", "candidate-model", "listing-model"):
        a.add_argument("--" + name)
    a.add_argument("--variants-confirmed", action="store_true")
    args = parser.parse_args(argv)
    db = open_store(args.db)
    try:
        if args.command == "list":
            print(json.dumps(pending(db), ensure_ascii=False, indent=2))
            return
        with closing(sqlite3.connect(args.commercial_db, timeout=5)) as cdb:
            review_id = approve(db, CommercialStore(cdb), candidate_id=args.candidate, source=args.source,
                                external_id=args.external_id, actor_ref=args.actor_ref, review_ref=args.review_ref,
                                candidate_evidence_ref=args.candidate_evidence_ref, candidate_gtin=args.candidate_gtin,
                                candidate_brand=args.candidate_brand, candidate_model=args.candidate_model,
                                listing_model=args.listing_model, variants_confirmed=args.variants_confirmed)
        print(json.dumps({"approved": review_id}))
    finally:
        db.close()


if __name__ == "__main__":
    main()

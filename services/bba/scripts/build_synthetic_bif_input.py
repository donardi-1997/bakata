#!/usr/bin/env python3
"""Create one isolated, synthetic BIF→BBA run input for QA acceptance.

This script seeds only temporary LocalReceipts/LocalHistory databases with a
fixed synthetic product. It makes no network calls and cannot touch WooCommerce.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile

from intelligence.bif_catalog import candidates, ingest_fixture
from intelligence.bif_filter import screen
from intelligence.dropify_capture import approval
from intelligence.research_local_census import LocalCensus
from intelligence.research_local_history import LocalHistory
from intelligence.research_local_receipts import LocalReceipts
from bba_runtime.bif_adapter import build_run_input


FIXTURE_CAMPAIGN = {
    "currency": "COP",
    "assumption_ref": "fixture-explicit-assumptions-v1",
    "costs": {
        "sale_price_minor": 9000000,
        "retained_cost_minor": 5000000,
        "failed_delivery_loss_minor": 1500000,
        "return_loss_minor": 2000000,
    },
    "plan": {
        "placed_orders": 10,
        "ad_cpa_minor": 1500000,
        "fixed_test_cost_minor": 1000000,
        "max_loss_minor": 36000000,
        "target_profit_per_placed_order_minor": 100000,
    },
    "scenarios": {
        "base": {"retained_bps": 8000, "failed_delivery_bps": 1500, "returned_bps": 500},
        "stress": {"retained_bps": 6000, "failed_delivery_bps": 3000, "returned_bps": 1000},
    },
}


def build_fixture_input(*, now: int | None = None, include_campaign: bool = True) -> dict:
    instant = int(datetime.now(timezone.utc).timestamp()) if now is None else now
    if type(instant) is not int or instant < 0:
        raise ValueError("Fixture clock must be a non-negative UTC epoch.")
    with tempfile.TemporaryDirectory(prefix="bakata-bba-bif-") as temporary:
        root = Path(temporary)
        receipts = LocalReceipts.initialize(root / "receipts.sqlite")
        history = LocalHistory.initialize(root / "history.sqlite")
        try:
            census = LocalCensus(receipts, "fixture-bba-synthetic-fixture")
            census.initialize(max_page=1)
            plan = census.start_window(
                last=1,
                until=instant + 600,
                now=instant,
                operator="ci-synthetic-fixture",
                source_ref="bba-synthetic-bif-fixture",
            )
            page = {
                "schema": "bakata-dropify-bridge-v1",
                "store_id": "7",
                "page": 1,
                "page_size": 10,
                "offset": 0,
                "possible_next": False,
                "captured_at": datetime.fromtimestamp(
                    instant, timezone.utc
                ).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "approval_ref": approval(plan["run"], 1),
                "query_sha256": hashlib.sha256(b"").hexdigest(),
                "rows": [{
                    "external_id": "1",
                    "sku": "BBA-FIXTURE-001",
                    "title": "Synthetic home storage organizer",
                    "type": "simple",
                    "base_price": "7000",
                    "suggested_price": "17000",
                    "simple_stock": 12,
                    "categories": ["Hogar"],
                    "warehouse": "Fixture only",
                }],
            }
            attempt = census.reserve(1, now=instant)["attempt"]
            census.persist(
                1,
                attempt,
                json.dumps(page, ensure_ascii=False, sort_keys=True).encode("utf-8"),
                now=instant,
            )
            census.close_window(now=instant)
            ingest_fixture(history, census, now=instant)
            filtered = screen(history, now=instant)
            run_id = "bba-synthetic-" + datetime.fromtimestamp(
                instant, timezone.utc
            ).strftime("%Y%m%dT%H%M%SZ")
            run_input = build_run_input(
                filtered,
                candidates(history, now=instant),
                run_id=run_id,
            )
        finally:
            history.close()
            receipts.close()

    if include_campaign:
        for candidate in run_input["candidates"]:
            # These are explicit synthetic scenario assumptions, not observed
            # cost, margin, demand or a spending authorization.
            candidate["campaign"] = FIXTURE_CAMPAIGN
    return run_input


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--without-campaign",
        action="store_true",
        help="leave cost and conversion assumptions unknown (default is a clearly labeled fixture scenario)",
    )
    args = parser.parse_args()
    result = build_fixture_input(include_campaign=not args.without_campaign)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

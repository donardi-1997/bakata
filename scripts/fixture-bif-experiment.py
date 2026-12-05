"""Disposable BIF proposal for negative import boundary tests.

Never generates a commercial decision. Independent approved-draft fixture is
produced by fixture-approved-draft.py and exercises the positive path.
"""
import hashlib
import json
import os
from contextlib import ExitStack, closing
from pathlib import Path
import tempfile
import time

from intelligence.bif_catalog import ingest_fixture
from intelligence.bif_filter import FilterPolicy
from intelligence.bif_market import FixtureListing, FixtureSearch, _digest
from intelligence.bif_economics import FixtureCosts
from intelligence.bif_orchestrator import plan, research_plan
from intelligence.bif_ledger import FunnelLedger
from intelligence.bif_experiments import ExperimentAssumption, SimulationBudget, prepare
from intelligence.campaign_economics import CampaignPlan, OutcomeMix
from intelligence.research_local_census import LocalCensus
from intelligence.research_local_history import LocalHistory
from intelligence.research_local_receipts import LocalReceipts
from intelligence.storage import encode
from test_research_local_census import raw

if os.environ.get("BAKATA_CI_FIXTURES") != "1":
    raise SystemExit("CI fixture required")

now = int(time.time())
with ExitStack() as stack:
    root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
    receipts = stack.enter_context(closing(LocalReceipts.initialize(root / "receipts.sqlite")))
    census = LocalCensus(receipts, "fixture-bif-import-boundary")
    census.initialize(max_page=1)
    window = census.start_window(last=1, until=now+600, now=now,
                                 operator="ci", source_ref="fixture-bif")
    attempt = census.reserve(1, now=now)["attempt"]
    data = json.loads(raw(window, 1, now, count=1, start=96))
    data["rows"][0].update(title="Botella acero 500 ml", categories=["Cocina"],
                           simple_stock=412, sku="025216", base_price="7000.25",
                           suggested_price="17000")
    census.persist(1, attempt, json.dumps(data).encode(), now=now)
    census.close_window(now=now)
    history = stack.enter_context(closing(LocalHistory.initialize(root / "history.sqlite")))
    ingest_fixture(history, census, now=now)
    frozen = plan(history, now=now, policy=FilterPolicy(shortlist_limit=1))
    ident, = frozen.shortlist
    searches = (FixtureSearch(ident, "ok", (
        FixtureListing("fixture:a", "Botella acero 500 ml", "COP", 5700000, True),)),)
    market, = research_plan(frozen, searches)
    costs = (FixtureCosts(ident, market["report_digest"], "fixture-cost", now,
                          2500000, 1200000, 100000, 200000, 0, 400),)
    ledger = stack.enter_context(closing(FunnelLedger.initialize(root / "runs.sqlite")))
    run = ledger.register(frozen, searches, costs, now=now)
    lease = ledger.claim(run, now=now)
    ledger.step(lease, now=now)
    ledger.step(lease, now=now)
    report = ledger.result(run)
    assumption = ExperimentAssumption(ident, "fixture-campaign", report["report_digest"],
                                      500000, 700000,
                                      CampaignPlan(10, 200000, 0, 10000000, 100000),
                                      OutcomeMix(9000, 700, 300), OutcomeMix(8000, 1500, 500))
    preview = prepare(ledger, run, (assumption,),
                      budget=SimulationBudget(2000000, 10000000), now=now)
    draft = preview["rows"][0]["draft"]
    assert draft is not None and preview["hypothetical_budget_respected"]
    assert preview["rows"][0]["campaign"]["status"] == "scenario-review-ready"
    print(encode({"preview": preview,
                  "wrapped_draft": {"plan": draft, "plan_sha256": _digest(draft)}}))

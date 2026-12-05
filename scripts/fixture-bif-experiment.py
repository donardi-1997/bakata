"""Disposable BIF proposal for negative import boundary tests.

Never generates a commercial decision. Independent approved-draft fixture is
produced by fixture-approved-draft.py and exercises the positive path.
"""
import hashlib
import secrets
import subprocess
import sys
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
from intelligence.bif_reviews import FixtureReviewLedger
from intelligence.bif_ci_review import persist_fixture_intent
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
    envelope = {"preview": preview,
                "wrapped_draft": {"plan": draft, "plan_sha256": _digest(draft)}}
    if sys.argv[1:] == []:
        print(encode(envelope))
    elif sys.argv[1:] == ["--review-roundtrip"]:
        reviews = stack.enter_context(closing(FixtureReviewLedger.initialize(root / "reviews.sqlite")))
        budget = SimulationBudget(2000000, 10000000)
        head = reviews.preview(ledger, run, ident, (assumption,), budget=budget, now=now)
        challenge = dict(schema="bakata-bif-ci-challenge-v1", nonce=secrets.token_hex(32),
                         run_id=run, candidate_id=ident,
                         preview_digest=head["preview_digest"],
                         previous_sha256=head["previous_sha256"],
                         wordpress_user_id=int(os.environ["BAKATA_DRAFT_REVIEWER"]))
        env = dict(os.environ, BAKATA_CI_BIF_PREVIEW=encode(envelope),
                   BAKATA_CI_BIF_CHALLENGE=encode(challenge))
        script = (Path(__file__).resolve().parent / "test-approved-draft-ci.php").read_text()
        process = subprocess.run(
            ["docker", "compose", "run", "--rm", "-T", "-e", "BAKATA_CI_FIXTURES=1",
             "-e", "BAKATA_CI_APPROVED_DRAFT", "-e", "BAKATA_CI_BIF_PREVIEW",
             "-e", "BAKATA_CI_BIF_CHALLENGE", "cli", "wp", "eval",
             script.split("\n", 1)[1]],
            env=env, stdout=subprocess.PIPE, text=True, check=True, timeout=180)
        prefix = "BAKATA_BIF_CI_INTENT="
        lines = [line[len(prefix):] for line in process.stdout.splitlines()
                 if line.startswith(prefix)]
        if len(lines) != 1 or len(lines[0]) > 8192:
            raise RuntimeError("Exactly one bounded CI intent required")
        receipt = json.loads(lines[0])
        # Exact challenge/preview binding and replay protection. Trusted child
        # process output only, not an HTTP bearer credential.
        recorded = persist_fixture_intent(reviews, ledger, run, (assumption,),
                                          budget=budget, challenge=challenge,
                                          receipt=receipt, now=int(time.time()))
        assert recorded["actor_ref"] == "fixture-wp-" + str(challenge["wordpress_user_id"])
        assert recorded["actor_authenticated"] is False
        assert recorded["commercial_authorized"] is False
        with closing(FixtureReviewLedger(root / "reviews.sqlite")) as reopened:
            assert reopened.history(ident) == [recorded]
            assert reopened.status(ledger, run, ident, (assumption,), budget=budget,
                                   now=int(time.time()))["fixture_review_current"]
            try:
                persist_fixture_intent(reopened, ledger, run, (assumption,),
                    budget=budget, challenge=challenge, receipt=receipt, now=int(time.time()))
            except ValueError:
                pass
            else:
                raise RuntimeError("Fixture intent replay accepted")
            assert len(reopened.history(ident)) == 1
        print("BIF CI identity intent persisted once; independent Woo draft assertions passed.")
    else:
        raise SystemExit("Unsupported fixture mode")


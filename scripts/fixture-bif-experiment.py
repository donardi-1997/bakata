"""Disposable BIF proposal for negative import boundary tests.

Never generates a commercial decision. Independent approved-draft fixture is
produced by fixture-approved-draft.py and exercises the positive path.
"""
import hashlib
from http.client import HTTPConnection
import secrets
import subprocess
import sys
import json
import os
import re
from contextlib import ExitStack, closing
from pathlib import Path
import tempfile
import time
from urllib.parse import urlencode, urlsplit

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


def local_store_get(path):
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        raise ValueError("Invalid local storefront path")
    connection = HTTPConnection("127.0.0.1", 8080, timeout=10)
    try:
        connection.request("GET", path, headers={
            "Host": "localhost:8080",
            "Accept": "application/json, text/html",
            "Cache-Control": "no-cache",
        })
        response = connection.getresponse()
        body = response.read(1024 * 1024 + 1)
        if len(body) > 1024 * 1024:
            raise RuntimeError("Local storefront response exceeded the fixture limit")
        return response.status, body
    finally:
        connection.close()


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
        product_id_lines = [line.removeprefix("BAKATA_CI_DRAFT_PRODUCT_ID=")
                            for line in process.stdout.splitlines()
                            if line.startswith("BAKATA_CI_DRAFT_PRODUCT_ID=")]
        permalink_lines = [line.removeprefix("BAKATA_CI_DRAFT_PERMALINK=")
                           for line in process.stdout.splitlines()
                           if line.startswith("BAKATA_CI_DRAFT_PERMALINK=")]
        if (len(product_id_lines) != 1
                or re.fullmatch(r"[1-9][0-9]{0,9}", product_id_lines[0]) is None):
            raise RuntimeError("Exactly one fixture product ID required")
        if len(permalink_lines) != 1:
            raise RuntimeError("Exactly one fixture product permalink required")
        product_id = int(product_id_lines[0])
        permalink = urlsplit(permalink_lines[0])
        if (permalink.scheme != "http" or permalink.hostname not in {"localhost", "127.0.0.1"}
                or permalink.port != 8080 or permalink.username is not None
                or permalink.password is not None or permalink.fragment):
            raise RuntimeError("Draft permalink escaped the isolated storefront")

        # Read-only anonymous requests prove the fixture draft is absent from
        # public product detail, category catalog, and its direct permalink.
        # WooCommerce 11.3.1 ProductsById returns 404 unless publicly viewable.
        api_status, _ = local_store_get(
            f"/wp-json/wc/store/v1/products/{product_id}")
        if api_status != 404:
            raise RuntimeError("Unpublished fixture draft is visible in Store API")
        approved_plan = json.loads(os.environ["BAKATA_CI_APPROVED_DRAFT"])["plan"]
        category_id = approved_plan["category_id"]
        if type(category_id) is not int or category_id <= 0:
            raise RuntimeError("Invalid isolated fixture category")
        catalog_status, catalog_body = local_store_get(
            "/wp-json/wc/store/v1/products?" +
            urlencode({"category": str(category_id), "per_page": "100"}))
        if catalog_status != 200:
            raise RuntimeError("Isolated Store API category read failed")
        catalog = json.loads(catalog_body)
        if not isinstance(catalog, list) or catalog:
            raise RuntimeError("Unpublished fixture draft is visible in category catalog")
        permalink_path = permalink.path or "/"
        if permalink.query:
            permalink_path += "?" + permalink.query
        permalink_status, _ = local_store_get(permalink_path)
        if permalink_status != 404:
            raise RuntimeError("Unpublished fixture draft permalink is publicly reachable")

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
        print("BIF CI identity intent persisted once; fixture draft is absent from public Store API and permalink.")
    else:
        raise SystemExit("Unsupported fixture mode")


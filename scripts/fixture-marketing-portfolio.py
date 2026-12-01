"""CI-only portfolio from a disposable, accepted review."""
import os
from pathlib import Path
import sys
if os.environ.get("BAKATA_CI_FIXTURES") != "1":
    raise SystemExit("Fixture mode required")
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"services/intelligence/tests"))
from test_marketing_review_store import MarketingReviewStoreTests
from intelligence.marketing_portfolio import report
from intelligence.experiment_ledger import canonical

case = MarketingReviewStoreTests()
try:
    case.setUp()
    case.prepare()
    case.save()
    print(canonical(report(case.ledger,[case.store])))
finally:
    case.doCleanups()

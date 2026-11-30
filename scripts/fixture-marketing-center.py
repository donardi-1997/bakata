"""CI-only marketing view from a real disposable ledger."""
import os
from pathlib import Path
import sys
if os.environ.get("BAKATA_CI_FIXTURES")!="1":
    raise SystemExit("Fixture mode required")
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"services/intelligence/tests"))
from test_marketing_evaluation import MarketingEvaluationTests
from intelligence.marketing_center import export,encode
case=MarketingEvaluationTests()
try:
    case.setUp()
    a=case.settle()
    print(encode(export(case.ledger,case.metrics,a,case.policy())))
finally:
    case.doCleanups()

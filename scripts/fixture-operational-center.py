"""Disposable CI export from the actual ICO ledger."""
import os
from pathlib import Path
import sys
if os.environ.get("BAKATA_CI_FIXTURES")!="1":
    raise SystemExit("Fixture mode required")
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"services/intelligence/tests"))
from test_product_lifecycle import LifecycleTests
from intelligence.operational_center import export, encode
case=LifecycleTests()
try:
    case.setUp()
    case.register(1)
    case.enroll(2)
    print(encode(export(case.ledger,case.config)))
finally:
    case.doCleanups()

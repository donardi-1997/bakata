"""Generate a disposable cross-language BIF contract fixture."""
import os
from pathlib import Path
import sys
import tempfile
from contextlib import closing

if os.environ.get("BAKATA_CI_FIXTURES") != "1":
    raise SystemExit("Fixture mode required")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"services/intelligence/tests"))
from test_bif_view import fixture, NOW
from intelligence.bif_ledger import FunnelLedger
from intelligence.bif_view import project
from intelligence.storage import encode

with tempfile.TemporaryDirectory() as tmp:
    with closing(FunnelLedger.initialize(Path(tmp)/"ledger.sqlite")) as ledger:
        run = fixture(ledger)
        lease = ledger.claim(run, now=NOW)
        ledger.step(lease, now=NOW)
        ledger.step(lease, now=NOW)
        print(encode(project(ledger, run, now=NOW)))

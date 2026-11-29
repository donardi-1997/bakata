"""Synthetic export used solely for disposable CI/browser checks."""
import os
import sys
from pathlib import Path

if os.environ.get("BAKATA_CI_FIXTURES") != "1":
    raise SystemExit("Fixture mode required")
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"services/intelligence/tests"))
from test_commercial_center import fixture
from intelligence.commercial_center import encode, export

print(encode(export(fixture())))

#!/usr/bin/env python3
"""Fixed package entrypoint; preserves the deployed wrapper's Python target.

Package layout mirrors repository paths beneath /usr/local/lib/bakata.
No installer and no activation authority.
"""
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))
if __name__ == "__main__":
    runpy.run_path(str(ROOT / "scripts/bakata_prod_release_executor.py"), run_name="__main__")

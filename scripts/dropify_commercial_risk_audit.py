#!/usr/bin/env python3
"""Static, non-authorizing diagnostic of the PR #326 commercial candidate."""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

SPEC = importlib.util.spec_from_file_location(
    "dropify_rollout_rehearsal", Path(__file__).with_name("dropify-rollout-rehearsal.py"))
REHEARSAL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(REHEARSAL)

ZIP_SHA = "13d36e4e004cf612418b4203547ea43cf9a3333f1bd15d54ef05681a0e8342e5"
TREE_SHA = "2f4c5df05a2ab10de8fdc021623e9bfba513f7b8b38d82719dc7eeaeb4a157f6"
MODEL = "clasess/models/ProductsModel.php"


def classify(files):
    """Report known hazards; absence is not evidence of safety."""
    source = files[MODEL].decode("utf-8")
    return {
        "direct_image_stream_present": "file_get_contents($image_url)" in source,
        "provider_import_mutation_present": '"importlist/importstore/1"' in source,
        "product_token_metadata_present": "'_dropi_token', $store[0]->token" in source,
        "existing_product_sync_present": "$productaction === 'SYNC'" in source,
        "published_variation_status_present": "'post_status' => 'publish'" in source,
    }


def audit(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1048576:
        raise ValueError("invalid candidate")
    if hashlib.sha256(path.read_bytes()).hexdigest() != ZIP_SHA:
        raise ValueError("candidate hash mismatch")
    files = REHEARSAL.archive_files(path)
    if REHEARSAL.tree_digest(files) != TREE_SHA:
        raise ValueError("candidate tree mismatch")
    return {"schema": "bakata-dropify-commercial-risk-audit-v1",
            "candidate_sha256": ZIP_SHA, "known_hazards": classify(files),
            "exhaustive": False, "installation_authorized": False,
            "provider_contacted": False}


if __name__ == "__main__":
    try:
        if len(sys.argv) != 2:
            raise ValueError("expected one candidate ZIP")
        print(json.dumps(audit(sys.argv[1]), sort_keys=True))
    except (OSError, ValueError, KeyError, UnicodeError):
        print(json.dumps({"status": "blocked", "installation_authorized": False}))
        sys.exit(2)

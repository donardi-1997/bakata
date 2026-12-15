#!/usr/bin/env python3
"""Deterministic package: only reviewed portal assets and inventory constants."""
import argparse
import hashlib
from pathlib import Path
import zipfile

ROOT=Path(__file__).resolve().parents[1]
FILES={"portal.py":"infra/ops-control/portal.py","index.html":"infra/ops-control/index.html",
       "app.js":"infra/ops-control/app.js","bakata_ops_inventory.py":"scripts/bakata_ops_inventory.py",
       "bakata_ops_targets.py":"scripts/bakata_ops_targets.py",
       "release_center.py":"infra/ops-control/release_center.py",
       "release_request_api.py":"infra/ops-control/release_request_api.py",
       "github_app.py":"infra/ops-control/github_app.py",
       "bab_aggregate.py":"infra/ops-control/bab_aggregate.py",
       "bci_topology.py":"scripts/bci_topology.py"}

def build(output):
    with output.open("xb") as stream, zipfile.ZipFile(stream,"w",compression=zipfile.ZIP_DEFLATED) as z:
        for name,source in sorted(FILES.items()):
            info=zipfile.ZipInfo(name,(1980,1,1,0,0,0))
            info.compress_type=zipfile.ZIP_DEFLATED
            info.external_attr=0o100644<<16
            z.writestr(info,(ROOT/source).read_bytes())
    return hashlib.sha256(output.read_bytes()).hexdigest()

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    print(build(parser.parse_args().output))

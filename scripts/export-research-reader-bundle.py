#!/usr/bin/env python3
"""Export the exact images that completed the hosted synthetic rehearsal.

No registry push, live approval, secret retrieval, or deployment.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
DEST=Path("/tmp/bakata-reader-candidate")
DB_REF="mariadb@sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5"
ID=re.compile(r"sha256:[0-9a-f]{64}")
SHA=re.compile(r"[0-9a-f]{40}")
DOCKER=["docker","--host","unix:///var/run/docker.sock"]
GIT=["git","-c","safe.directory="+str(ROOT)]


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def command(args):
    return subprocess.check_output(args,cwd=ROOT,text=True,timeout=30).strip()


def main():
    if os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted":
        raise ValueError("Hosted CI export only")
    worker,database,proxy=sys.argv[1:]
    ids=(worker,database,proxy)
    if not all(ID.fullmatch(i) for i in ids) or len(set(ids))!=3:
        raise ValueError("Exact tested image IDs required")
    for ident in ids:
        if command(DOCKER+["image","inspect","--format","{{.Id}}",ident])!=ident:
            raise ValueError("Image identity mismatch")
    if command(DOCKER+["image","inspect","--format","{{.Id}}",DB_REF])!=database:
        raise ValueError("Database pin mismatch")
    if command(DOCKER+["image","inspect","--format","{{.Config.User}}",worker])!="33:33":
        raise ValueError("Worker identity mismatch")
    if command(DOCKER+["image","inspect","--format","{{.Config.User}}",proxy])!="65534:65534":
        raise ValueError("Proxy identity mismatch")
    commit=command(GIT+["rev-parse","HEAD"])
    if not SHA.fullmatch(commit) or commit!=os.environ.get("GITHUB_SHA"):
        raise ValueError("CI checkout mismatch")
    event=json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    pr=event.get("pull_request",{})
    head=pr.get("head",{}).get("sha",commit)
    base=pr.get("base",{}).get("sha",commit)
    if not SHA.fullmatch(head) or not SHA.fullmatch(base):
        raise ValueError("Source binding missing")
    DEST.mkdir(mode=0o700)
    images=DEST/"reader-images.tar.gz"
    with images.open("xb") as target:
        producer=subprocess.Popen(DOCKER+["image","save",worker,database,proxy],stdout=subprocess.PIPE)
        try:
            with producer.stdout:
                compressor=subprocess.run(["gzip","-n","-1"],stdin=producer.stdout,stdout=target,
                                          timeout=180,check=True)
            if producer.wait(timeout=15)!=0:
                raise ValueError("Image export failed")
        finally:
            if producer.poll() is None:
                producer.kill()
                producer.wait(timeout=5)
    service=DEST/"reader-service.tar.gz"
    # git archive exports committed source only; never runtime files or a .git directory.
    subprocess.run(GIT+["archive","--format=tar.gz","--output="+str(service),commit,
                    "services/intelligence/intelligence",
                    "scripts/research_live_staged_service.py","scripts/research_live_pki.py",
                    "infra/research-worker/systemd/bakata-staged-pilot.service",
                    "infra/research-worker/systemd/bakata-live-pilot-recovery.service"],cwd=ROOT,check=True,timeout=45)
    manifest={"schema":"bakata-reader-synthetic-bundle-v2","checkout":commit,"head":head,"base":base,
              "run_id":os.environ["GITHUB_RUN_ID"],"attempt":os.environ["GITHUB_RUN_ATTEMPT"],
              "images":{"worker":worker,"database":database,"proxy":proxy},
              "database_reference":DB_REF,"provider_calls":0,
              "scope":"synthetic-only","files":{p.name:{"sha256":digest(p),"bytes":p.stat().st_size}
                                               for p in (images,service)}}
    (DEST/"manifest.json").write_text(json.dumps(manifest,sort_keys=True,indent=2)+"\n")
    for p in DEST.iterdir():
        p.chmod(0o644)
    DEST.chmod(0o755)
    print("Exact tested reader images and committed service bundle exported; synthetic only")


if __name__=="__main__":main()

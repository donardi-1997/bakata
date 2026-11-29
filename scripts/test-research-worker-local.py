"""Hosted CI only: capture and separately verify durable local catalog evidence.

The worker sees /exchange, never the host-only receipt directory. Moto is used
only for the existing synthetic credential gate during capture.
"""
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import time

from intelligence.dropify_bridge import decode
from intelligence.dropify_capture import policy,approval
from intelligence.research_local_receipts import LocalReceipts
from intelligence.research_worker import coordinate

CRASH_EXIT=82


def check(condition,message):
    if not condition:
        raise ValueError(message)


def capture(exchange,ledger,plan,crash):
    import boto3
    from botocore.config import Config
    from moto import mock_aws
    from intelligence.research_credentials import SecretBinding,SCHEMA
    from intelligence.research_fixture_gate import FixtureCredentialGate

    directory=Path(exchange)
    check(not directory.is_symlink() and directory.is_dir() and
          directory.stat().st_uid==33 and directory.stat().st_gid==33 and
          not directory.stat().st_mode & 0o077,"Private exchange required")
    check(directory.resolve()!=ledger.parent.resolve() and
          directory.resolve() not in ledger.resolve().parents and
          ledger.parent.resolve() not in directory.resolve().parents,
          "Evidence must be outside exchange")
    r=LocalReceipts.initialize(ledger)
    try:
        if crash:
            finish=r._finish
            def crash_after_evidence(plan,page,*args):
                if page==2:
                    os._exit(CRASH_EXIT)
                return finish(plan,page,*args)
            r._finish=crash_after_evidence
        with mock_aws():
            sm=boto3.client("secretsmanager",region_name="us-east-1",
                aws_access_key_id="fixture",aws_secret_access_key="fixture",
                aws_session_token="fixture",config=Config(retries={"total_max_attempts":1}))
            secret=sm.create_secret(Name="bakata/research/dropify/fixture-ci",
                SecretString=json.dumps({"schema":SCHEMA,"store_id":"7","token":"ci-only-token-canary"}))
            arn=secret["ARN"]
            gate=FixtureCredentialGate(sm,SecretBinding(arn,secret["VersionId"],arn.split(":")[4],"7"))
            result=coordinate(exchange,r,plan,credential_gate=gate)
        check(not crash,"Expected coordinator interruption did not occur")
        check(result=={"state":"terminal-page-observed","pages":2,"rows":13,
              "coverage_verified":False,"provider_queries":0},"Unexpected capture result")
        check((directory/"mtls-pages.json").read_text().strip()=='{"pages":2}',"mTLS completion marker missing")
        check(all(b"ci-only-token-canary" not in f.read_bytes() for f in directory.glob("*.json")),
              "Unexpected credential in exchange")
        try:
            coordinate(exchange,r,plan)
        except ValueError:
            pass
        else:
            raise ValueError("Duplicate coordinator accepted")
    finally:
        r.close()


def verify(ledger,plan,recover):
    # No worker, exchange, credential gate or boto3 client here. The caller
    # must have verified termination of both containers before invoking us.
    r=LocalReceipts(ledger)
    try:
        now=int(time.time())
        if recover:
            first=r.status(plan,1)
            second=r.status(plan,2)
            check(first["page"]["state"]=="archived" and
                  second["page"]["state"]=="reserved" and
                  second["requires_reconciliation"] and
                  second["run"]["next_page"]==2,"Expected interrupted checkpoint")
            attempt=second["page"]["attempt"]
            before=r._read_evidence(r._object_key(plan,2),attempt)
            result=r.recover(plan,2,attempt,now=now)
            check(result["state"]=="terminal-page-observed" and result["provider_queries"]==0
                  and result["sha256"]==before[1] and result["version_id"]==before[2],
                  "Recovered evidence changed")
        ids=[]
        versions=set()
        for page,expected in ((1,10),(2,3)):
            state=r.status(plan,page)
            receipt=state["page"]
            check(receipt["state"]=="archived" and not state["requires_reconciliation"]
                  and receipt["rows"]==expected,"Unconfirmed page")
            raw,digest,version=r._read_evidence(receipt["object_key"],receipt["attempt"],receipt["version_id"])
            check(digest==receipt["sha256"]==hashlib.sha256(raw).hexdigest()
                  and version==receipt["version_id"] and b"canary" not in raw,"Invalid saved evidence")
            at,data=decode(raw,datetime.fromtimestamp(now,timezone.utc))
            check(data["store_id"]=="7" and data["page"]==page and data["page_size"]==10
                  and data["approval_ref"]==approval(plan["run"],page),"Evidence scope mismatch")
            ids.extend(int(x["external_id"]) for x in data["rows"])
            versions.add(version)
        third=r.status(plan,3)
        check(third["page"] is None and third["run"]["state"]=="terminal-page-observed"
              and third["run"]["next_page"]==3 and third["control"]["state"]=="idle",
              "Unexpected terminal checkpoint")
        check(ids==list(range(1000,1013)) and len(versions)==2 and
              r.db.execute("SELECT COUNT(*) FROM evidence").fetchone()[0]==2,
              "Unexpected catalog cardinality")
        try:
            r.reserve(plan,3,now=now)
        except ValueError:
            pass
        else:
            raise ValueError("Terminal checkpoint permitted a third request")
        print("local durable evidence verified:", "recovered-after-crash" if recover else "reopened-after-success",
              "pages=2 products=13 versions=2 provider_queries=0",flush=True)
    finally:
        r.close()


def main():
    check(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
          and (os.getuid(),os.getgid())==(33,33),"Disposable hosted CI identity required")
    mode,ledger,run,expiry,*extra=sys.argv[1:]
    check(mode in ("capture","crash","verify","recover"),"Unknown fixture operation")
    ledger=Path(ledger)
    plan=policy(run,"7",1,3,int(expiry),"ci-research","fixture-task-v1")
    if mode in ("capture","crash"):
        check(len(extra)==1,"Explicit private exchange required")
        capture(extra[0],ledger,plan,mode=="crash")
    else:
        check(not extra,"Verification does not accept exchange or connector")
        verify(ledger,plan,mode=="recover")


if __name__=="__main__":
    main()

"""Single-request pilot consumer. No scheduler or background retries."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from .agentcore_discovery import discover, REGION
from .observed_market import validate

HEX = re.compile(r"[0-9a-f]{64}")

def _id(value):
    if not isinstance(value, str) or not HEX.fullmatch(value):
        raise ValueError("invalid identity")
    return value

def run_once(identity, request_id, *, claim, finish, invoke, clock=time.time, planner=None,
             planner_strategy="grounded-choice-v1"):
    """Reserve before network. Every uncertain outcome consumes its reservation."""
    identity, request_id = _id(identity), _id(request_id)
    reserved = claim(identity, request_id)
    attempt_id = _id(reserved["attempt_id"])
    try:
        packet = reserved["snapshot"]
        if packet["identity"] != identity or packet["request_id"] != request_id:
            raise ValueError("claim mismatch")
        now = int(clock())
        validate(packet, now)
        out = discover(packet, now=now, invoke=invoke, enabled=True, planner=planner,
                       planner_strategy=planner_strategy)
    except Exception:
        finish(request_id, attempt_id, "uncertain", None, None)
        raise
    # A failed completion write leaves a reservation; never invoke again.
    finish(request_id, attempt_id, "completed", out["returned_count"], len(out["references"]))
    return out

class WordPress:
    def __init__(self, repo):
        self.repo = Path(repo).resolve()
    def _call(self, code):
        command = ["docker","compose","run","--rm","--no-deps","-T","--pull","never",
                   "cli","wp","eval",code]
        result = subprocess.run(command,cwd=self.repo,capture_output=True,text=True,
                                timeout=60,check=True)
        return json.loads(result.stdout)
    def claim(self, identity, request):
        return self._call(r"echo wp_json_encode(\Bakata\Core\Intelligence\ObservedResearchAttempt::claim("
                          + "'"+_id(identity)+"','"+_id(request)+"',time()));")
    def finish(self, request, attempt, state, returned, references):
        if state not in ("completed","uncertain"):
            raise ValueError("state")
        def num(n):
            if n is None: return "null"
            if type(n) is not int or not 0<=n<=3: raise ValueError("count")
            return str(n)
        args = "'"+_id(request)+"','"+_id(attempt)+"','"+state+"',"+num(returned)+","+num(references)+",time()"
        if self._call(r"\Bakata\Core\Intelligence\ObservedResearchAttempt::finish("+args+"); echo 'true';") is not True:
            raise RuntimeError("unconfirmed finish")

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo",required=True)
    p.add_argument("--identity",required=True)
    p.add_argument("--request",required=True)
    p.add_argument("--expected-account",required=True)
    p.add_argument("--execute-once",action="store_true",required=True)
    args=p.parse_args(argv)
    if not re.fullmatch(r"[0-9]{12}",args.expected_account):
        p.error("expected AWS account required")
    try:
        _id(args.identity);_id(args.request)
        # SDK and account must be ready before reserving a paid operation.
        import boto3
        from botocore.config import Config
        config=Config(retries={"total_max_attempts":1},connect_timeout=5,read_timeout=30)
        session=boto3.Session()
        account=session.client("sts",region_name=REGION,config=config).get_caller_identity()["Account"]
        if account!=args.expected_account:
            raise ValueError("AWS account mismatch")
        client=session.client("bedrock-agentcore",region_name=REGION,config=config)
        wp=WordPress(args.repo)
        out=run_once(args.identity,args.request,claim=wp.claim,finish=wp.finish,invoke=client.invoke_web_search)
    except Exception as error:
        print("Discovery not confirmed: "+type(error).__name__,file=sys.stderr)
        return 1
    # Interactive output only. Do not redirect to a retained log or archive.
    print(json.dumps(out,ensure_ascii=False))
    return 0

if __name__=="__main__":
    raise SystemExit(main())

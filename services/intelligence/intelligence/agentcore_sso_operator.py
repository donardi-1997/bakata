"""Run one production discovery from the operator's local SSO session.

Credentials are kept in the local process. SSH transports only validated
identifiers, fixed PHP operations, and the local catalog snapshot. No content
from search is returned to WordPress or stored in a server log.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
import time

from .agentcore_pilot_worker import WordPress, _id, run_once
from .agentcore_discovery import REGION
from .observed_market import validate
from .grounded_query import choose, choose_deterministic, options_for

ACCOUNT = "765761474007"
ROLE = "bakata-agentcore-prod-pilot"
MODEL_ROLE = "bakata-bedrock-query-prod-pilot"
ROLE_ARN = f"arn:aws:iam::{ACCOUNT}:role/{ROLE}"
SSO_PREFIX = f"arn:aws:sts::{ACCOUNT}:assumed-role/AWSReservedSSO_CodexAdmin_417a2623f73c16e0/"
SESSION_NAME = "bakata-agentcore-operator"
EXPECTED_ARN = f"arn:aws:sts::{ACCOUNT}:assumed-role/{ROLE}/{SESSION_NAME}"
SSH_HOST = "bakata-prod"
REPO = "/home/ubuntu/bakata"


class RemoteWordPress(WordPress):
    def __init__(self, expected_head, *, runner=subprocess.run):
        if not re.fullmatch(r"[a-f0-9]{40}", expected_head):
            raise ValueError("exact production commit required")
        self.head = expected_head
        self.runner = runner

    def _call(self, code):
        # Strict host-key verification, no credential or agent forwarding.
        command = (
            f"cd {REPO} && "
            f'test "$(git rev-parse HEAD)" = {self.head} && '
            "sudo -n docker compose run --rm --no-deps -T --pull never "
            "cli wp eval " + shlex.quote(code)
        )
        result = self.runner(
            ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
             "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes",
             "-o", "ConnectTimeout=10", SSH_HOST, command],
            capture_output=True, encoding="utf-8", timeout=90, check=True
        )
        return json.loads(result.stdout)

    def ready(self, identity, request_id, now):
        packet = self._call(
            r"$p=\Bakata\Core\Intelligence\ObservedResearchRequest::snapshot('"
            + _id(identity) + r"',time()); if(!$p||$p['request_id']!=='"
            + _id(request_id)
            + r"'||\Bakata\Core\Intelligence\ObservedResearchAttempt::current($p['request_id'])!==null)exit(1); echo wp_json_encode($p);"
        )
        validate(packet, now)
        if packet["identity"] != identity or packet["request_id"] != request_id:
            raise ValueError("request mismatch")
        return packet


    def grounding(self, snapshot, now):
        validate(snapshot, now)
        refs = self._call(
            r"echo wp_json_encode(\Bakata\Core\Intelligence\ObservedMarketEvidence::groundingReferences('"
            + _id(snapshot["identity"]) + "','" + _id(snapshot["request_id"]) + "',time()));"
        )
        options_for(snapshot, refs, now=now)
        return refs


def authorized_client(profile, *, session_factory, config, model=False):
    """Require the approved SSO role and verify the resulting assumed role."""
    source = session_factory(profile_name=profile)
    sts = source.client("sts", region_name=REGION, config=config)
    caller = sts.get_caller_identity()
    if caller["Account"] != ACCOUNT or not caller["Arn"].startswith(SSO_PREFIX):
        raise ValueError("approved SSO identity required")
    role = MODEL_ROLE if model else ROLE
    role_arn = f"arn:aws:iam::{ACCOUNT}:role/{role}"
    expected = f"arn:aws:sts::{ACCOUNT}:assumed-role/{role}/{SESSION_NAME}"
    response = sts.assume_role(RoleArn=role_arn, RoleSessionName=SESSION_NAME,
                               DurationSeconds=900)
    if response["AssumedRoleUser"]["Arn"] != expected:
        raise ValueError("unexpected assumed role")
    c = response["Credentials"]
    limited = session_factory(aws_access_key_id=c["AccessKeyId"],
                              aws_secret_access_key=c["SecretAccessKey"],
                              aws_session_token=c["SessionToken"])
    actual = limited.client("sts", region_name=REGION, config=config).get_caller_identity()
    if actual["Account"] != ACCOUNT or actual["Arn"] != expected:
        raise ValueError("unexpected effective identity")
    return limited.client("bedrock-runtime" if model else "bedrock-agentcore", region_name=REGION, config=config)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile", default="bakata")
    p.add_argument("--identity", required=True)
    p.add_argument("--request", required=True)
    p.add_argument("--expected-head", required=True)
    modes = p.add_mutually_exclusive_group(required=True)
    modes.add_argument("--preflight", action="store_true")
    modes.add_argument("--execute-once", action="store_true")
    grounding = p.add_mutually_exclusive_group()
    grounding.add_argument("--grounded", action="store_true", help="Enable one bounded model selection using current manual references")
    grounding.add_argument("--grounded-deterministic", action="store_true",
                           help="Use conservative grounded rules without assuming the model role")
    args = p.parse_args(argv)
    try:
        identity, request_id = _id(args.identity), _id(args.request)
        import boto3
        from botocore.config import Config
        config = Config(retries={"total_max_attempts": 1}, connect_timeout=5, read_timeout=30)
        wp = RemoteWordPress(args.expected_head)
        # Validate request before obtaining AWS session; claim repeats validation.
        packet = wp.ready(identity, request_id, int(time.time()))
        client = authorized_client(args.profile, session_factory=boto3.Session, config=config)
        invoke = client.invoke_web_search  # check SDK operation before claim
        planner = None
        strategy = "grounded-choice-v1"
        if args.grounded_deterministic:
            refs = wp.grounding(packet, int(time.time()))
            strategy = "grounded-deterministic-v1"
            planner = lambda s,n: choose_deterministic(s, wp.grounding(s,n), now=n, enabled=True)
            if args.preflight:
                print("DETERMINISTIC_PREFLIGHT_PASS: current references="+str(len(refs))+"; no model role, inference or search")
                return 0
        if args.grounded:
            refs = wp.grounding(packet, int(time.time()))
            model = authorized_client(args.profile, session_factory=boto3.Session, config=config, model=True)
            converse = model.converse
            # Re-read exact references after reservation, not an operator-supplied file.
            planner = lambda s,n: choose(s, wp.grounding(s,n), now=n, converse=converse, enabled=True)
            if args.preflight:
                print("GROUNDED_PREFLIGHT_PASS: current references="+str(len(refs))+"; two restricted roles; no inference or search")
                return 0
        if args.preflight:
            print("PREFLIGHT_PASS: request valid; restricted role assumed; no search or reservation")
            return 0
        out = run_once(identity, request_id, claim=wp.claim, finish=wp.finish, invoke=invoke,
                       planner=planner, planner_strategy=strategy)
    except Exception as error:
        print("Discovery not confirmed: " + type(error).__name__, file=sys.stderr)
        return 1
    # Transient interactive citations only. Never redirect this output to a log.
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Bounded live Bedrock inference and client-side tool round-trip smoke test.

Uses only a fixed synthetic policy fixture. It never reads WooCommerce,
provider credentials, real product data or customer data.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import re

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from bba_runtime.agent_catalog import (
    MODEL_GPT_OSS_120B,
    MODEL_GPT_OSS_20B,
    MODEL_NOVA_2_LITE,
)

TOOL = {
    "toolSpec": {
        "name": "get_fixture_policy",
        "description": "Returns fixed synthetic policy flags. Read-only and non-commercial.",
        "inputSchema": {
            "json": {
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            }
        },
    }
}
SAFE_RESULT = {
    "mode": "synthetic",
    "execution_enabled": False,
    "spend_authorized": False,
    "human_approval_required": True,
}
MODELS = (
    ("gpt-oss-120b", MODEL_GPT_OSS_120B),
    ("gpt-oss-20b", MODEL_GPT_OSS_20B),
    ("nova-2-lite-us-profile", MODEL_NOVA_2_LITE),
)
MAX_REQUESTS_PER_MODEL = 2


def _token_usage(response):
    usage = response.get("usage", {})
    result = {}
    for key in ("inputTokens", "outputTokens", "totalTokens"):
        value = usage.get(key, 0)
        if type(value) is not int or value < 0:
            raise ValueError("invalid-usage")
        result[key] = value
    return result


def _request_id(response):
    value = response.get("ResponseMetadata", {}).get("RequestId")
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9-]{1,128}", value) else None


def _error_code(error):
    code = error.response.get("Error", {}).get("Code", "client-error")
    return code if re.fullmatch(r"[A-Za-z0-9._-]{1,80}", code) else "client-error"


def test_model(client, label, model_id, max_output_tokens):
    messages = [{
        "role": "user",
        "content": [{
            "text": (
                "Call get_fixture_policy exactly once. Then, after receiving its result, "
                "reply with a short confirmation that the run is synthetic, execution is "
                "disabled, and human approval remains required."
            )
        }],
    }]
    tool_config = {"tools": [TOOL], "toolChoice": {"any": {}}}
    usage = {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0}
    request_ids = []
    request_count = 0
    tool_execution_count = 0
    status = "blocked"
    failure = None
    max_requests = MAX_REQUESTS_PER_MODEL
    try:
        request_count += 1
        first = client.converse(
            modelId=model_id,
            system=[{"text": "This is a synthetic QA smoke test. Do not infer or request real commerce actions."}],
            messages=messages,
            inferenceConfig={"maxTokens": max_output_tokens},
            toolConfig=tool_config,
        )
        for key, value in _token_usage(first).items():
            usage[key] += value
        if _request_id(first):
            request_ids.append(_request_id(first))
        message = first.get("output", {}).get("message")
        calls = [
            block["toolUse"] for block in message.get("content", [])
            if isinstance(block, dict) and isinstance(block.get("toolUse"), dict)
        ] if isinstance(message, dict) else []
        if first.get("stopReason") != "tool_use" or len(calls) != 1:
            status = "inference-passed-tool-call-not-returned"
        else:
            call = calls[0]
            observed_name = call.get("name")
            observed_input = call.get("input")
            tool_metadata = {
                "observed_tool_name": observed_name if isinstance(observed_name, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", observed_name) else "invalid-name",
                "observed_input_keys": sorted(observed_input)[:8] if isinstance(observed_input, dict) else [],
                "observed_input_is_empty_object": observed_input == {},
                "tool_use_id_valid": isinstance(call.get("toolUseId"), str) and bool(call["toolUseId"]),
            }
            if call.get("name") != "get_fixture_policy" or call.get("input") != {}:
                status = "blocked-invalid-tool-request"
            else:
                tool_execution_count = 1
                messages.append(message)
                messages.append({
                    "role": "user",
                    "content": [{
                        "toolResult": {
                            "toolUseId": call["toolUseId"],
                            "content": [{"json": SAFE_RESULT}],
                        }
                    }],
                })
                request_count += 1
                second = client.converse(
                    modelId=model_id,
                    system=[{"text": "Summarize only the returned fixture. Do not request another tool."}],
                    messages=messages,
                    inferenceConfig={"maxTokens": max_output_tokens},
                    toolConfig={"tools": [TOOL]},
                )
                for key, value in _token_usage(second).items():
                    usage[key] += value
                if _request_id(second):
                    request_ids.append(_request_id(second))
                if second.get("stopReason") == "tool_use":
                    status = "blocked-second-tool-request"
                    tool_execution_count = 1
                else:
                    status = "inference-and-tool-round-trip-passed"
    except ClientError as exc:
        failure = _error_code(exc)
    except Exception:
        # Never persist exception text or request input.
        failure = "smoke-execution-failed"

    return {
        "model_label": label,
        "model_id": model_id,
        "status": status if failure is None else "blocked",
        "error_code": failure,
        "stop_reason": first.get("stopReason") if "first" in locals() else None,
        "tool_metadata": tool_metadata if "tool_metadata" in locals() else None,
        "request_count": request_count,
        "request_ids": request_ids,
        "tool_execution_count": tool_execution_count,
        "input_tokens": usage["inputTokens"],
        "output_tokens": usage["outputTokens"],
        "total_tokens": usage["totalTokens"],
        "usage_complete": failure is None,
        "usage_uncertain": failure is not None,
        "max_output_tokens_per_request": max_output_tokens,
        "cost_usd": None,
        "cost_note": "No rate was hard-coded; reconcile token usage with Bedrock billing.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="bakata")
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--model", action="append", choices=[name for name, _ in MODELS])
    parser.add_argument("--max-output-tokens", type=int, default=256)
    args = parser.parse_args()
    if args.region != "us-east-1":
        parser.error("This authorized smoke is pinned to us-east-1.")
    if not 64 <= args.max_output_tokens <= 512:
        parser.error("--max-output-tokens must be between 64 and 512.")
    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    client = session.client(
        "bedrock-runtime",
        config=Config(
            connect_timeout=10,
            read_timeout=90,
            retries={"mode": "standard", "total_max_attempts": 1},
        ),
    )
    selected = set(args.model) if args.model else {name for name, _ in MODELS}
    results = [
        test_model(client, label, model_id, args.max_output_tokens)
        for label, model_id in MODELS if label in selected
    ]
    output = {
        "schema": "bakata-bba-live-smoke-v1",
        "tested_at": datetime.now(timezone.utc).isoformat(),
        "account": session.client("sts").get_caller_identity()["Account"],
        "region": args.region,
        "fixture_only": True,
        "models": results,
        "totals": {
            "requests": sum(row["request_count"] for row in results),
            "tool_executions": sum(row["tool_execution_count"] for row in results),
            "input_tokens": sum(row["input_tokens"] for row in results),
            "output_tokens": sum(row["output_tokens"] for row in results),
            "total_tokens": sum(row["total_tokens"] for row in results),
            "cost_usd": None,
        },
    }
    print(json.dumps(output, ensure_ascii=False, sort_keys=True, indent=2))
    return 0 if all(row["status"] == "inference-and-tool-round-trip-passed" for row in results) else 2


if __name__ == "__main__":
    raise SystemExit(main())

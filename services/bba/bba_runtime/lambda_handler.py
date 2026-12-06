"""AWS Lambda entry point for one bounded BBA run."""
from __future__ import annotations

import json
import os
import re
import time

import boto3
from botocore.config import Config

from .agent_catalog import model_assignments, model_fallbacks
from .contracts import normalize_input, normalize_observed_page
from .input_loader import resolve_input_with_provenance, scheduled_time_utc
from .memory import DynamoRunMemory
from .orchestrator import run_agents

MAX_EVENT_BYTES = 128 * 1024
AUTHORIZED_ACCOUNT = "765761474007"


def handler(event, context):
    invoked_arn = getattr(context, "invoked_function_arn", "")
    if (
        not isinstance(invoked_arn, str)
        or f":{AUTHORIZED_ACCOUNT}:" not in invoked_arn
        or not invoked_arn.startswith("arn:aws:lambda:us-east-1:")
    ):
        raise RuntimeError("runtime-account-or-region-not-authorized")
    region = os.environ.get("AWS_REGION", "us-east-1")
    if region != "us-east-1":
        raise RuntimeError("runtime-region-not-authorized")
    data_bucket = os.environ.get("BAKATA_BBA_DATA_BUCKET", "")
    if not re.fullmatch(r"bakata-bba-[a-z0-9-]{1,64}", data_bucket):
        raise RuntimeError("data-bucket-not-configured")
    s3 = boto3.client("s3", region_name=region)
    raw, input_provenance = resolve_input_with_provenance(
        event,
        s3_client=s3,
        bucket=data_bucket,
    )
    if len(json.dumps(raw, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > MAX_EVENT_BYTES:
        raise ValueError("event-input-too-large")
    if raw.get("schema") == "bakata-bif-observed-page-v1":
        if not (
            event.get("scheduled") is False
            and input_provenance.get("kind") == "s3-versioned"
            and input_provenance.get("pinned") is True
            and input_provenance.get("key", "").startswith(
                "inputs/qa/bif-observed/"
            )
        ):
            raise ValueError("observed-input-requires-pinned-manual-s3")
        normalized = normalize_observed_page(
            raw, source_snapshot=input_provenance
        )
    else:
        normalized = normalize_input(raw)
    table_name = os.environ.get("BAKATA_BBA_MEMORY_TABLE", "")
    if not re.fullmatch(r"bakata-bba-[a-z0-9-]{1,40}", table_name):
        raise RuntimeError("memory-table-not-configured")

    assignment_text = os.environ.get("BAKATA_BBA_MODEL_ASSIGNMENTS", "")
    assignments = json.loads(assignment_text) if assignment_text else None
    resolved_assignments = model_assignments(assignments)
    fallback_text = os.environ.get("BAKATA_BBA_MODEL_FALLBACKS", "")
    fallbacks = json.loads(fallback_text) if fallback_text else None
    model_fallbacks(resolved_assignments, fallbacks)
    scheduled = event.get("scheduled") is True
    scheduled_time = (
        scheduled_time_utc(event.get("scheduled_time")).strftime("%Y-%m-%dT%H:%M:%SZ")
        if scheduled else None
    )
    invocation_id = getattr(context, "aws_request_id", None)
    runtime_trace = {
        "trigger_kind": "scheduled" if scheduled else "manual",
        "scheduled_time": scheduled_time,
        "invocation_id": invocation_id,
    }
    client = boto3.client(
        "bedrock-runtime",
        region_name=region,
        config=Config(
            connect_timeout=5,
            read_timeout=30,
            retries={"mode": "standard", "total_max_attempts": 1},
        ),
    )
    dynamodb = boto3.resource("dynamodb", region_name=region)
    memory = DynamoRunMemory(dynamodb.Table(table_name))
    if not memory.claim(normalized["run_id"], normalized["input_digest"]):
        reason_code = memory.claim_failure_reason or "run-claim-failed"
        return {
            "schema": "bakata-bba-run-result-v1",
            "run_id": normalized["run_id"],
            "input_digest": normalized["input_digest"],
            "mode": normalized["mode"],
            "status": "concurrency-blocked" if reason_code == "another-bba-run-is-active" else "duplicate-run-blocked",
            "reason_code": reason_code,
            "completed_agent_count": 0,
            "blocked_agents": [],
            "reports": [],
            "telemetry": [],
            "usage": {
                "request_count": 0, "tool_call_count": 0,
                "input_tokens": 0, "output_tokens": 0,
                "total_tokens": 0, "cost_usd": None,
            },
            "human_approval_required": True,
            "execution_enabled": False,
            "commercial_authorized": False,
            "actions_taken": [],
        }
    try:
        result = run_agents(
            normalized,
            client,
            assignments=assignments,
            fallbacks=fallbacks,
            memory_store=memory,
            runtime_trace=runtime_trace,
        )
    except Exception as exc:
        code = getattr(exc, "reason_code", None)
        response = getattr(exc, "response", None)
        if not isinstance(code, str) and isinstance(response, dict):
            code = response.get("Error", {}).get("Code")
        if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", code):
            code = "runtime-interrupted"
        try:
            memory.interrupt(normalized["run_id"], code)
        except Exception:
            # The in-flight-agent marker and expiring lease remain the recovery boundary.
            pass
        raise
    result["source_snapshot"] = input_provenance
    result_key = "runs/qa/" + normalized["run_id"] + "/result.json"
    try:
        saved = s3.put_object(
            Bucket=data_bucket,
            Key=result_key,
            Body=json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"),
            ContentType="application/json",
            ServerSideEncryption="AES256",
            Metadata={"input-sha256": normalized["input_digest"], "result-schema": "bakata-bba-run-result-v1"},
        )
        result["s3_export_status"] = "saved"
        result["s3_result_ref"] = result_key
        version_id = saved.get("VersionId") if isinstance(saved, dict) else None
        if isinstance(version_id, str) and version_id and version_id != "null":
            result["s3_result_version_id"] = version_id
    except Exception:
        # The DDB memory record is still authoritative; don't re-invoke models
        # to retry an uncertain export write.
        result["s3_export_status"] = "failed"
    # CloudWatch receives only run metadata, counts and statuses. Never log
    # prompts, tool payloads, generated text, secrets or customer data.
    print(json.dumps({
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [{
                "Namespace": "Bakata/BBA",
                "Dimensions": [["Environment"]],
                "Metrics": [
                    {"Name": "CompletedAgents", "Unit": "Count"},
                    {"Name": "BlockedAgents", "Unit": "Count"},
                    {"Name": "BedrockRequests", "Unit": "Count"},
                    {"Name": "ToolCalls", "Unit": "Count"},
                    {"Name": "InputTokens", "Unit": "Count"},
                    {"Name": "OutputTokens", "Unit": "Count"},
                    {"Name": "ElapsedMs", "Unit": "Milliseconds"},
                    {"Name": "AgentErrors", "Unit": "Count"},
                    {"Name": "Fallbacks", "Unit": "Count"},
                    {"Name": "UsageUncertainAgents", "Unit": "Count"},
                ],
            }],
        },
        "Environment": "qa",
        "event": "bba-run-finished",
        "run_id": result["run_id"],
        "input_digest": result["input_digest"],
        "invocation_id": invocation_id,
        "trigger_kind": result["runtime_trace"]["trigger_kind"],
        "scheduled_time": result["runtime_trace"]["scheduled_time"],
        "status": result["status"],
        "mode": result["mode"],
        "completed_agent_count": result["completed_agent_count"],
        "blocked_agents": result["blocked_agents"],
        "BlockedAgents": len(result["blocked_agents"]),
        "CompletedAgents": result["completed_agent_count"],
        "BedrockRequests": result["usage"]["request_count"],
        "ToolCalls": result["usage"]["tool_call_count"],
        "InputTokens": result["usage"]["input_tokens"],
        "OutputTokens": result["usage"]["output_tokens"],
        "ElapsedMs": result["runtime_trace"]["elapsed_ms"],
        "AgentErrors": result["runtime_trace"]["error_count"],
        "Fallbacks": result["runtime_trace"]["fallback_count"],
        "UsageUncertainAgents": result["runtime_trace"]["uncertain_agent_count"],
        "usage": result["usage"],
    }, sort_keys=True, separators=(",", ":")))
    return result

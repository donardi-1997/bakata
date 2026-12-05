"""Bounded twelve-agent coordinator with explicit checkpoints and usage totals."""
from __future__ import annotations

import re

from .agent_catalog import (
    AGENT_BY_ID,
    MAX_MODEL_TURNS,
    PIPELINE_ORDER,
    model_assignments,
)
from .bedrock_runtime import AgentRunError, BedrockAgentRunner, _empty_report
from .contracts import deterministic_decision_summary
from .tools import ReadOnlyToolbox

MAX_AGENT_COUNT = 12
MAX_REQUESTS_PER_AGENT = MAX_MODEL_TURNS
MAX_RUN_REQUESTS = MAX_AGENT_COUNT * MAX_REQUESTS_PER_AGENT
MAX_RUN_INPUT_TOKENS = 800_000
MAX_RUN_OUTPUT_TOKENS = MAX_RUN_REQUESTS * 512


def _error_code(exc: Exception) -> str:
    if isinstance(exc, AgentRunError):
        return exc.reason_code
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        code = response.get("Error", {}).get("Code")
        if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,80}", code):
            return "bedrock-" + code
    if isinstance(exc, ValueError):
        message = str(exc)
        if re.fullmatch(r"[a-z0-9-]{1,80}", message):
            return message
    return "agent-execution-failed"


def run_agents(
    context: dict,
    client,
    *,
    assignments: dict[str, str] | None = None,
    memory_store=None,
) -> dict:
    """Run all twelve roles once; never retry an uncertain model invocation."""
    if len(PIPELINE_ORDER) != MAX_AGENT_COUNT:
        raise ValueError("BBA runtime requires the complete twelve-agent pipeline.")
    resolved_assignments = model_assignments(assignments)
    reports: dict[str, dict] = {}
    telemetry: list[dict] = []
    aggregate = {
        "agent_count": 0,
        "request_count": 0,
        "tool_call_count": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
    }

    prior_memory = []
    if memory_store is not None:
        try:
            prior_memory = memory_store.recent(limit=5)
        except Exception:
            # Historical memory is advisory, not a reason to bypass current
            # evidence or fail open. The director receives an explicit gap.
            prior_memory = [{"status": "unavailable", "reason_code": "memory-read-failed"}]

    run_context = {**context, "prior_run_memory": prior_memory}
    toolbox = ReadOnlyToolbox(run_context, reports)
    runner = BedrockAgentRunner(client, assignments=resolved_assignments)

    for agent_id in PIPELINE_ORDER:
        if aggregate["request_count"] + MAX_REQUESTS_PER_AGENT > MAX_RUN_REQUESTS:
            reports[agent_id] = _empty_report(
                context["run_id"], agent_id, "blocked", "run-request-budget-exhausted"
            )
            continue
        if aggregate["input_tokens"] >= MAX_RUN_INPUT_TOKENS:
            reports[agent_id] = _empty_report(
                context["run_id"], agent_id, "blocked", "run-input-token-budget-exhausted"
            )
            continue
        if aggregate["output_tokens"] >= MAX_RUN_OUTPUT_TOKENS:
            reports[agent_id] = _empty_report(
                context["run_id"], agent_id, "blocked", "run-output-token-budget-exhausted"
            )
            continue
        try:
            report, usage = runner.run(agent_id, run_context, toolbox)
            reports[agent_id] = report
            telemetry.append(usage)
            aggregate["agent_count"] += 1
            for key in (
                "request_count", "tool_call_count", "input_tokens",
                "output_tokens", "total_tokens",
            ):
                aggregate[key] += usage[key]
            if memory_store is not None:
                try:
                    memory_store.checkpoint(context["run_id"], agent_id, report, usage)
                except Exception:
                    # Do not repeat inference just because checkpoint storage
                    # failed; surface the loss in the eventual run result.
                    usage["checkpoint_status"] = "failed"
        except Exception as exc:
            code = _error_code(exc)
            failed_usage = (
                exc.telemetry if isinstance(exc, AgentRunError) else {
                    "agent_id": agent_id,
                    "model_id": resolved_assignments[agent_id],
                    "status": "blocked",
                    "request_count": 0,
                    "tool_call_count": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "cost_usd": None,
                }
            )
            failed_usage["error_code"] = code
            telemetry.append(failed_usage)
            for key in (
                "request_count", "tool_call_count", "input_tokens",
                "output_tokens", "total_tokens",
            ):
                aggregate[key] += failed_usage.get(key, 0)
            reports[agent_id] = _empty_report(
                context["run_id"], agent_id, "blocked", code
            )

    complete = all(
        reports.get(agent_id, {}).get("runtime_status") == "completed"
        for agent_id in PIPELINE_ORDER
    )
    failed = [
        agent_id for agent_id in PIPELINE_ORDER
        if reports.get(agent_id, {}).get("runtime_status") != "completed"
    ]
    result = {
        "schema": "bakata-bba-run-result-v1",
        "run_id": context["run_id"],
        "input_digest": context["input_digest"],
        "mode": context["mode"],
        "decision_summary": deterministic_decision_summary(context),
        "status": "completed" if complete else ("blocked" if not aggregate["agent_count"] else "partial"),
        "agent_order": list(PIPELINE_ORDER),
        "completed_agent_count": aggregate["agent_count"],
        "blocked_agents": failed,
        "reports": [reports[agent_id] for agent_id in PIPELINE_ORDER],
        "telemetry": telemetry,
        "usage": {
            **aggregate,
            "max_request_count": MAX_RUN_REQUESTS,
            "max_output_tokens_per_request": 512,
            "model_ids": sorted(set(resolved_assignments.values())),
            "cost_usd": None,
            "cost_note": "No se estima dinero sin tarifa de cuenta/modelo verificada; conciliar con Cost Explorer.",
        },
        "human_approval_required": True,
        "execution_enabled": False,
        "commercial_authorized": False,
        "actions_taken": [],
    }
    if memory_store is not None:
        try:
            memory_store.finish(result)
            result["persistence_status"] = "saved"
        except Exception:
            result["persistence_status"] = "failed"
    else:
        result["persistence_status"] = "not-configured"
    return result

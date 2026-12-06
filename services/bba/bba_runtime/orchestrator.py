"""Bounded twelve-agent coordinator with explicit checkpoints and usage totals."""
from __future__ import annotations

import re
import time

from .agent_catalog import (
    AGENT_BY_ID,
    ALLOWED_MODEL_IDS,
    MAX_MODEL_TURNS,
    PIPELINE_ORDER,
    model_assignments,
    model_fallbacks,
)
from .bedrock_runtime import AgentRunError, BedrockAgentRunner, _empty_report
from .contracts import OUTPUT_KEYS, deterministic_decision_summary, validate_agent_output
from .tools import ReadOnlyToolbox, evidence_aliases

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
    fallbacks: dict[str, list[str]] | None = None,
    memory_store=None,
    runtime_trace: dict | None = None,
) -> dict:
    """Run or resume the twelve roles without replaying uncertain model work."""
    if not isinstance(context, dict) or context.get("mode") != "synthetic":
        raise ValueError("unsupported-context-mode")
    if len(PIPELINE_ORDER) != MAX_AGENT_COUNT:
        raise ValueError("BBA runtime requires the complete twelve-agent pipeline.")
    resolved_assignments = model_assignments(assignments)
    resolved_fallbacks = model_fallbacks(resolved_assignments, fallbacks)
    started = time.monotonic()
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
    recovered = {}
    if memory_store is not None and callable(getattr(memory_store, "checkpoints", None)):
        recovered = memory_store.checkpoints(context["run_id"], context["input_digest"])
        known_refs = set(context["known_evidence_refs"]) | set(evidence_aliases(context))
        for agent_id, checkpoint in recovered.items():
            if agent_id not in AGENT_BY_ID or not isinstance(checkpoint, dict):
                raise ValueError("invalid-agent-checkpoint")
            saved_report = checkpoint.get("report")
            saved_usage = checkpoint.get("usage")
            if not isinstance(saved_report, dict) or not isinstance(saved_usage, dict):
                raise ValueError("invalid-agent-checkpoint")
            report_payload = {key: saved_report.get(key) for key in OUTPUT_KEYS}
            validate_agent_output(
                report_payload,
                run_id=context["run_id"],
                agent_id=agent_id,
                known_refs=known_refs,
            )
            runtime_status = saved_report.get("runtime_status")
            status = saved_usage.get("status")
            if (
                runtime_status not in {"completed", "blocked"}
                or status != runtime_status
                or not isinstance(saved_usage.get("model_id"), str)
                or saved_usage.get("model_id") not in ALLOWED_MODEL_IDS
            ):
                raise ValueError("invalid-agent-checkpoint")
            model_ids = saved_usage.get("model_ids", [saved_usage["model_id"]])
            if (
                not isinstance(model_ids, list)
                or len(model_ids) > 2
                or any(
                    not isinstance(model_id, str) or model_id not in ALLOWED_MODEL_IDS
                    for model_id in model_ids
                )
                or len(set(model_ids)) != len(model_ids)
            ):
                raise ValueError("invalid-agent-checkpoint")
            for key, maximum in (
                ("request_count", MAX_MODEL_TURNS),
                ("tool_call_count", MAX_MODEL_TURNS),
                ("input_tokens", MAX_RUN_INPUT_TOKENS),
                ("output_tokens", MAX_MODEL_TURNS * 512),
                ("total_tokens", MAX_RUN_INPUT_TOKENS + MAX_MODEL_TURNS * 512),
                ("elapsed_ms", 180_000),
                ("fallback_count", 1),
                ("retry_count", 1),
            ):
                value = saved_usage.get(key, 0)
                if type(value) is not int or not 0 <= value <= maximum:
                    raise ValueError("invalid-agent-checkpoint")
            if saved_usage.get("total_tokens", 0) != (
                saved_usage.get("input_tokens", 0) + saved_usage.get("output_tokens", 0)
            ):
                raise ValueError("invalid-agent-checkpoint")
            if saved_usage.get("fallback_count", 0) != max(0, len(model_ids) - 1):
                raise ValueError("invalid-agent-checkpoint")
            request_ids = saved_usage.get("request_ids", [])
            if (
                not isinstance(request_ids, list)
                or len(request_ids) > MAX_MODEL_TURNS
                or any(not isinstance(value, str)
                       or not re.fullmatch(r"[A-Za-z0-9-]{1,128}", value)
                       for value in request_ids)
            ):
                raise ValueError("invalid-agent-checkpoint")
            if not isinstance(saved_usage.get("usage_uncertain", False), bool):
                raise ValueError("invalid-agent-checkpoint")
            fallback_errors = saved_usage.get("fallback_errors", [])
            if (
                not isinstance(fallback_errors, list)
                or len(fallback_errors) > 1
                or any(not isinstance(value, str)
                       or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", value)
                       for value in fallback_errors)
                or saved_usage.get("cost_usd") is not None
                or not isinstance(saved_usage.get("cost_note", ""), str)
                or len(saved_usage.get("cost_note", "")) > 240
            ):
                raise ValueError("invalid-agent-checkpoint")
            report = dict(saved_report)
            report["runtime_status"] = runtime_status
            reports[agent_id] = report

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
    runner = BedrockAgentRunner(
        client,
        assignments=resolved_assignments,
        fallbacks=resolved_fallbacks,
    )

    for agent_id in PIPELINE_ORDER:
        if agent_id in recovered:
            usage = recovered[agent_id]["usage"]
            telemetry.append(usage)
            if reports[agent_id]["runtime_status"] == "completed":
                aggregate["agent_count"] += 1
            for key in (
                "request_count", "tool_call_count", "input_tokens",
                "output_tokens", "total_tokens",
            ):
                aggregate[key] += usage.get(key, 0)
            continue

        uncertain_agent = getattr(memory_store, "recovery_uncertain_agent", None)
        if agent_id == uncertain_agent:
            code = "prior-agent-outcome-uncertain"
            report = _empty_report(context["run_id"], agent_id, "blocked", code)
            usage = {
                "agent_id": agent_id,
                "model_id": resolved_assignments[agent_id],
                "model_ids": [],
                "status": "blocked",
                "request_count": 0,
                "tool_call_count": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "elapsed_ms": 0,
                "request_ids": [],
                "fallback_count": 0,
                "fallback_errors": [],
                "retry_count": 0,
                "usage_uncertain": True,
                "error_code": code,
                "cost_usd": None,
                "cost_note": "Resultado previo incierto; no se repitió la inferencia.",
            }
            reports[agent_id] = report
            telemetry.append(usage)
            if memory_store is not None:
                memory_store.checkpoint(
                    context["run_id"], agent_id, report, usage,
                    input_digest=context["input_digest"],
                )
            continue

        if aggregate["request_count"] + MAX_REQUESTS_PER_AGENT > MAX_RUN_REQUESTS:
            code = "run-request-budget-exhausted"
            report = _empty_report(context["run_id"], agent_id, "blocked", code)
            usage = _blocked_usage(agent_id, resolved_assignments[agent_id], code)
            reports[agent_id] = report
            telemetry.append(usage)
            if memory_store is not None:
                memory_store.checkpoint(
                    context["run_id"], agent_id, report, usage,
                    input_digest=context["input_digest"],
                )
            continue
        if aggregate["input_tokens"] >= MAX_RUN_INPUT_TOKENS:
            code = "run-input-token-budget-exhausted"
            report = _empty_report(context["run_id"], agent_id, "blocked", code)
            usage = _blocked_usage(agent_id, resolved_assignments[agent_id], code)
            reports[agent_id] = report
            telemetry.append(usage)
            if memory_store is not None:
                memory_store.checkpoint(
                    context["run_id"], agent_id, report, usage,
                    input_digest=context["input_digest"],
                )
            continue
        if aggregate["output_tokens"] >= MAX_RUN_OUTPUT_TOKENS:
            code = "run-output-token-budget-exhausted"
            report = _empty_report(context["run_id"], agent_id, "blocked", code)
            usage = _blocked_usage(agent_id, resolved_assignments[agent_id], code)
            reports[agent_id] = report
            telemetry.append(usage)
            if memory_store is not None:
                memory_store.checkpoint(
                    context["run_id"], agent_id, report, usage,
                    input_digest=context["input_digest"],
                )
            continue

        if memory_store is not None and callable(getattr(memory_store, "begin_agent", None)):
            memory_store.begin_agent(context["run_id"], agent_id)
        try:
            report, usage = runner.run(agent_id, run_context, toolbox)
        except Exception as exc:
            code = _error_code(exc)
            failed_usage = (
                exc.telemetry if isinstance(exc, AgentRunError) else {
                    "agent_id": agent_id,
                    "model_id": resolved_assignments[agent_id],
                    "model_ids": [],
                    "status": "blocked",
                    "request_count": 0,
                    "tool_call_count": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                    "elapsed_ms": 0,
                    "request_ids": [],
                    "fallback_count": 0,
                    "fallback_errors": [],
                    "retry_count": 0,
                    "usage_uncertain": False,
                    "cost_usd": None,
                    "cost_note": "No se estimó el costo.",
                }
            )
            failed_usage.setdefault("error_code", code)
            report = _empty_report(context["run_id"], agent_id, "blocked", code)
            usage = failed_usage
        reports[agent_id] = report
        telemetry.append(usage)
        if report.get("runtime_status") == "completed":
            aggregate["agent_count"] += 1
        for key in (
            "request_count", "tool_call_count", "input_tokens",
            "output_tokens", "total_tokens",
        ):
            aggregate[key] += usage.get(key, 0)
        if memory_store is not None:
            # A model result must be durable before another role can spend tokens.
            memory_store.checkpoint(
                context["run_id"], agent_id, report, usage,
                input_digest=context["input_digest"],
            )

    complete = all(
        reports.get(agent_id, {}).get("runtime_status") == "completed"
        for agent_id in PIPELINE_ORDER
    )
    failed = [
        agent_id for agent_id in PIPELINE_ORDER
        if reports.get(agent_id, {}).get("runtime_status") != "completed"
    ]
    trace_input = runtime_trace if isinstance(runtime_trace, dict) else {}
    trigger_kind = trace_input.get("trigger_kind", "manual")
    scheduled_time = trace_input.get("scheduled_time")
    invocation_id = trace_input.get("invocation_id")
    if trigger_kind not in {"manual", "scheduled"}:
        raise ValueError("invalid-runtime-trigger")
    if trigger_kind == "manual" and scheduled_time is not None:
        raise ValueError("invalid-runtime-trigger")
    if trigger_kind == "scheduled" and (
        not isinstance(scheduled_time, str)
        or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", scheduled_time)
    ):
        raise ValueError("invalid-runtime-trigger")
    if invocation_id is not None and (
        not isinstance(invocation_id, str)
        or not re.fullmatch(r"[A-Za-z0-9-]{1,128}", invocation_id)
    ):
        invocation_id = None
    trace = {
        "trigger_kind": trigger_kind,
        "scheduled_time": scheduled_time,
        "invocation_id": invocation_id,
        "attempt": max(1, getattr(memory_store, "attempt_number", 1) or 1),
        "resumed": bool(getattr(memory_store, "resumed", False)),
        "elapsed_ms": max(0, int((time.monotonic() - started) * 1000)),
        "error_count": len(failed),
        "fallback_count": sum(event.get("fallback_count", 0) for event in telemetry),
        "uncertain_agent_count": sum(
            event.get("usage_uncertain") is True for event in telemetry
        ),
    }
    used_models = {
        model_id
        for event in telemetry
        for model_id in event.get("model_ids", [event.get("model_id")])
        if model_id in ALLOWED_MODEL_IDS
    }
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
        "runtime_trace": trace,
        "usage": {
            **aggregate,
            "max_request_count": MAX_RUN_REQUESTS,
            "max_output_tokens_per_request": 512,
            "model_ids": sorted(used_models),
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
            try:
                memory_store.interrupt(context["run_id"], "run-finish-persistence-failed")
            except Exception:
                pass
    else:
        result["persistence_status"] = "not-configured"
    return result


def _blocked_usage(agent_id: str, model_id: str, error_code: str) -> dict:
    return {
        "agent_id": agent_id,
        "model_id": model_id,
        "model_ids": [],
        "status": "blocked",
        "request_count": 0,
        "tool_call_count": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "elapsed_ms": 0,
        "request_ids": [],
        "fallback_count": 0,
        "fallback_errors": [],
        "retry_count": 0,
        "usage_uncertain": False,
        "error_code": error_code,
        "cost_usd": None,
        "cost_note": "No se estimó el costo.",
    }

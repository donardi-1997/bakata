"""Bounded Amazon Bedrock Converse adapter; no implicit model fallback."""
from __future__ import annotations

import json
import re
import time

from .agent_catalog import (
    MAX_MODEL_TURNS,
    MAX_TOOL_CALLS,
    MAX_TOTAL_TOOL_CALLS,
    MAX_OUTPUT_TOKENS,
    AGENT_BY_ID,
    MODEL_GPT_OSS_120B,
    MODEL_GPT_OSS_20B,
    REASONING_EFFORT,
    model_assignments,
    model_fallbacks,
    system_prompt,
)
from .contracts import validate_agent_output
from .tools import (
    ReadOnlyToolbox,
    agent_report_tool_config,
    bedrock_tool_config,
    evidence_aliases,
    tool_result_json,
)

SAFE_RETRYABLE_PROVIDER_ERRORS = frozenset({
    "ThrottlingException",
    "ServiceUnavailableException",
    "ModelNotReadyException",
})
SAFE_FALLBACK_PROVIDER_ERRORS = SAFE_RETRYABLE_PROVIDER_ERRORS | frozenset({
    "AccessDeniedException",
    "ResourceNotFoundException",
})
MAX_SAFE_PROVIDER_RETRIES = 1
RETRY_BACKOFF_SECONDS = 0.2


def _provider_error_code(exc: Exception) -> str | None:
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return None
    code = response.get("Error", {}).get("Code")
    return code if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,80}", code) else None


def _exception_request_id(exc: Exception) -> str | None:
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return None
    metadata = response.get("ResponseMetadata", {})
    request_id = metadata.get("RequestId") if isinstance(metadata, dict) else None
    return request_id if isinstance(request_id, str) and re.fullmatch(r"[A-Za-z0-9-]{1,128}", request_id) else None


class AgentRunError(RuntimeError):
    """Sanitized failure with token/request telemetry accumulated so far."""

    def __init__(self, reason_code: str, telemetry: dict):
        super().__init__(reason_code)
        self.reason_code = reason_code
        self.telemetry = telemetry


def _usage(response: dict) -> dict:
    usage = response.get("usage", {})
    values = {}
    for name in ("inputTokens", "outputTokens", "totalTokens"):
        value = usage.get(name, 0)
        if type(value) is not int or value < 0:
            raise ValueError("Bedrock returned invalid token usage.")
        values[name] = value
    return values


def _text_output(message: dict) -> str:
    blocks = message.get("content", [])
    return "\n".join(
        block["text"] for block in blocks
        if isinstance(block, dict) and isinstance(block.get("text"), str)
    )


def _empty_report(run_id: str, agent_id: str, status: str, reason: str) -> dict:
    return {
        "run_id": run_id,
        "agent_id": agent_id,
        "status": "blocked",
        "summary": reason[:800],
        "facts": [],
        "hypotheses": [],
        "evidence_refs": [],
        "missing_data": [reason[:160]],
        "recommendation": "Sin recomendación: la ejecución quedó bloqueada.",
        "human_approval_required": True,
        "actions_taken": [],
        "runtime_status": status,
    }


def _parse_report(text: str, *, run_id: str, agent_id: str, known_refs: set[str]) -> dict:
    try:
        value = json.loads(text)
    except (json.JSONDecodeError, TypeError, RecursionError) as exc:
        raise ValueError("agent-output-is-not-json") from exc
    validate_agent_output(value, run_id=run_id, agent_id=agent_id, known_refs=known_refs)
    return value


def _normalize_report_refs(report: dict, alias_map: dict[str, str]) -> dict:
    normalized = dict(report)
    normalized["evidence_refs"] = [
        alias_map.get(reference, reference) for reference in report["evidence_refs"]
    ]
    for key in ("facts", "hypotheses"):
        normalized[key] = [
            {
                **claim,
                "evidence_refs": [
                    alias_map.get(reference, reference)
                    for reference in claim["evidence_refs"]
                ],
            }
            for claim in report[key]
        ]
    return normalized


class BedrockAgentRunner:
    """Run one role with a strict tool allowlist and at most two tool round-trips."""

    def __init__(
        self,
        client,
        *,
        assignments: dict[str, str] | None = None,
        fallbacks: dict[str, list[str]] | None = None,
        sleep=None,
    ):
        self.client = client
        self.assignments = model_assignments(assignments)
        self.fallbacks = model_fallbacks(self.assignments, fallbacks)
        self._sleep = sleep or time.sleep

    def run(self, agent_id: str, context: dict, toolbox: ReadOnlyToolbox) -> tuple[dict, dict]:
        if agent_id not in AGENT_BY_ID:
            raise ValueError("Unknown BBA agent.")
        agent = AGENT_BY_ID[agent_id]
        model_id = self.assignments[agent_id]
        agent_fallbacks = self.fallbacks[agent_id]
        fallback_index = 0
        model_ids = [model_id]
        fallback_errors = []
        messages = [{
            "role": "user",
            "content": [{
                "text": (
                    "Analiza solo esta corrida y cita referencias de evidencia. "
                    "Usa herramientas permitidas cuando aporten evidencia. No atribuyas "
                    "actualidad ni cobertura global a la página sintética. Entrega el "
                    "informe según el contrato del sistema, preferiblemente con submit_agent_report. Contexto: "
                    + json.dumps(context, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                )
            }],
        }]
        alias_map = evidence_aliases(context)
        known_refs = set(context["known_evidence_refs"]) | set(alias_map)
        tool_config = bedrock_tool_config(agent.allowed_tools)
        usage_total = {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0}
        tool_calls = 0
        evidence_tool_calls = 0
        rejected_tool_batches = 0
        request_ids = []
        request_count = 0
        response_count = 0
        retry_count = 0
        total_retry_count = 0
        uncertain_failure = False
        started = time.monotonic()

        try:
            turn = 0
            while turn < MAX_MODEL_TURNS:
                if request_count >= MAX_MODEL_TURNS:
                    raise ValueError("agent-request-budget-exhausted")
                turn_index = turn
                request_count += 1
                report_tool = agent_report_tool_config(
                    strict=model_id in {MODEL_GPT_OSS_120B, MODEL_GPT_OSS_20B}
                )["tools"][0]
                request_tool_config = (
                    {**tool_config, "toolChoice": {"any": {}}}
                    if turn_index == 0 else
                    {
                        "tools": tool_config["tools"] + [report_tool],
                        "toolChoice": {"any": {}},
                    }
                    if turn_index == 1 else
                    {
                        "tools": [report_tool],
                        "toolChoice": {"tool": {"name": "submit_agent_report"}},
                    }
                )
                try:
                    response = self.client.converse(
                        modelId=model_id,
                        system=[{"text": system_prompt(agent, context["run_id"])}],
                        messages=messages,
                        inferenceConfig={"maxTokens": MAX_OUTPUT_TOKENS},
                        toolConfig=request_tool_config,
                        **(
                            {"additionalModelRequestFields": {"reasoning_effort": REASONING_EFFORT}}
                            if model_id in {MODEL_GPT_OSS_120B, MODEL_GPT_OSS_20B}
                            else {}
                        ),
                    )
                except Exception as exc:
                    code = _provider_error_code(exc)
                    failed_request_id = _exception_request_id(exc)
                    if failed_request_id:
                        request_ids.append(failed_request_id)
                    if code in SAFE_RETRYABLE_PROVIDER_ERRORS:
                        if retry_count < MAX_SAFE_PROVIDER_RETRIES and request_count < MAX_MODEL_TURNS:
                            retry_count += 1
                            total_retry_count += 1
                            self._sleep(RETRY_BACKOFF_SECONDS * retry_count)
                            continue
                    if (
                        code in SAFE_FALLBACK_PROVIDER_ERRORS
                        and fallback_index < len(agent_fallbacks)
                        and request_count < MAX_MODEL_TURNS
                    ):
                        fallback_errors.append(code)
                        model_id = agent_fallbacks[fallback_index]
                        model_ids.append(model_id)
                        fallback_index += 1
                        retry_count = 0
                        continue
                    if code not in SAFE_FALLBACK_PROVIDER_ERRORS:
                        uncertain_failure = True
                    raise
                turn_usage = _usage(response)
                response_count += 1
                for key in usage_total:
                    usage_total[key] += turn_usage[key]
                request_id = response.get("ResponseMetadata", {}).get("RequestId")
                if isinstance(request_id, str) and re.fullmatch(r"[A-Za-z0-9-]{1,128}", request_id):
                    request_ids.append(request_id)
                stop_reason = response.get("stopReason")
                message = response.get("output", {}).get("message")
                if not isinstance(message, dict) or not isinstance(message.get("content"), list):
                    raise ValueError("bedrock-response-invalid")
                turn += 1
                if stop_reason != "tool_use":
                    report = _parse_report(
                        _text_output(message), run_id=context["run_id"],
                        agent_id=agent_id, known_refs=known_refs,
                    )
                    report = _normalize_report_refs(report, alias_map)
                    report["runtime_status"] = "completed"
                    break

                requests = [
                    block["toolUse"] for block in message["content"]
                    if isinstance(block, dict) and isinstance(block.get("toolUse"), dict)
                ]
                if not requests:
                    raise ValueError("agent-tool-call-limit")
                report_requests = [
                    request for request in requests
                    if request.get("name") == "submit_agent_report"
                ]
                if report_requests:
                    if any(
                        not isinstance(request.get("toolUseId"), str)
                        or not request["toolUseId"]
                        for request in requests
                    ):
                        raise ValueError("agent-tool-call-invalid")
                    if len(requests) == 1 and turn_index > 0:
                        tool_calls += 1
                        if tool_calls > MAX_TOTAL_TOOL_CALLS:
                            raise ValueError("agent-tool-call-limit")
                        report = validate_agent_output(
                            report_requests[0].get("input"),
                            run_id=context["run_id"],
                            agent_id=agent_id,
                            known_refs=known_refs,
                        )
                        report = _normalize_report_refs(report, alias_map)
                        report["runtime_status"] = "completed"
                        break

                    if rejected_tool_batches >= 1 or turn_index + 1 >= MAX_MODEL_TURNS:
                        raise ValueError("agent-report-tool-batch-invalid")
                    evidence_requests = [
                        request for request in requests
                        if request.get("name") != "submit_agent_report"
                    ]
                    if evidence_tool_calls + len(evidence_requests) > MAX_TOOL_CALLS:
                        raise ValueError("agent-tool-call-limit")
                    evidence_valid = all(
                        request.get("name") in agent.allowed_tools
                        and isinstance(request.get("input"), dict)
                        for request in evidence_requests
                    )
                    results = []
                    for request in requests:
                        if request.get("name") == "submit_agent_report":
                            results.append(self._tool_result(request, {
                                "error": "report-tool-must-be-requested-alone",
                                "instruction": "Submit the final report in a separate tool call.",
                            }, status="error"))
                        elif evidence_valid:
                            result = toolbox.execute(
                                request["name"], request["input"],
                                allowed_tools=agent.allowed_tools,
                            )
                            results.append(self._tool_result(request, result))
                        else:
                            results.append(self._tool_result(request, {
                                "error": "tool-request-rejected",
                                "instruction": "Use only the exact allowlisted read-only tools.",
                            }, status="error"))
                    if evidence_valid:
                        evidence_tool_calls += len(evidence_requests)
                        tool_calls += len(evidence_requests)
                    rejected_tool_batches += 1
                    messages.append(message)
                    messages.append({"role": "user", "content": results})
                    continue
                if turn_index + 1 >= MAX_MODEL_TURNS:
                    raise ValueError("agent-report-tool-required")
                if evidence_tool_calls + len(requests) > MAX_TOOL_CALLS:
                    raise ValueError("agent-tool-call-limit")
                if any(
                    not isinstance(request.get("toolUseId"), str)
                    or not request["toolUseId"]
                    for request in requests
                ):
                    raise ValueError("agent-tool-call-invalid")
                # Validate the whole batch before executing any requested tool.
                if any(
                    request.get("name") not in agent.allowed_tools
                    or not isinstance(request.get("input"), dict)
                    for request in requests
                ):
                    if rejected_tool_batches >= 1:
                        raise ValueError("agent-requested-disallowed-tool")
                    results = [
                        self._tool_result(request, {
                            "error": "tool-request-rejected",
                            "instruction": "Use only the exact allowlisted read-only tools.",
                        }, status="error")
                        for request in requests
                    ]
                    rejected_tool_batches += 1
                    messages.append(message)
                    messages.append({"role": "user", "content": results})
                    continue
                results = []
                for request in requests:
                    result = toolbox.execute(
                        request["name"], request["input"], allowed_tools=agent.allowed_tools
                    )
                    results.append(self._tool_result(request, result))
                tool_calls += len(requests)
                evidence_tool_calls += len(requests)
                messages.append(message)
                messages.append({"role": "user", "content": results})
            else:
                raise ValueError("agent-model-turn-limit")
        except Exception as exc:
            code = _provider_error_code(exc) or (
                exc.reason_code if isinstance(exc, AgentRunError)
                else str(exc) if isinstance(exc, ValueError)
                else "agent-execution-failed"
            )
            if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", code):
                code = "agent-execution-failed"
            elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
            error_telemetry = {
                "agent_id": agent_id,
                "model_id": model_id,
                "model_ids": model_ids,
                "status": "blocked",
                "request_count": request_count,
                "tool_call_count": tool_calls,
                "input_tokens": usage_total["inputTokens"],
                "output_tokens": usage_total["outputTokens"],
                "total_tokens": usage_total["totalTokens"],
                "elapsed_ms": elapsed_ms,
                "request_ids": request_ids,
                "fallback_count": len(model_ids) - 1,
                "fallback_errors": fallback_errors,
                "retry_count": total_retry_count,
                "usage_uncertain": uncertain_failure,
                "error_code": code,
                "cost_note": "Tarifa no fijada; conciliar con la factura de Bedrock.",
                "cost_usd": None,
            }
            raise AgentRunError(
                "bedrock-" + code if _provider_error_code(exc) else code,
                error_telemetry,
            ) from None

        elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
        telemetry = {
            "agent_id": agent_id,
            "model_id": model_id,
            "model_ids": model_ids,
            "status": "completed",
            "request_count": request_count,
            "tool_call_count": tool_calls,
            "input_tokens": usage_total["inputTokens"],
            "output_tokens": usage_total["outputTokens"],
            "total_tokens": usage_total["totalTokens"],
            "elapsed_ms": elapsed_ms,
            "request_ids": request_ids,
            "fallback_count": len(model_ids) - 1,
            "fallback_errors": fallback_errors,
            "retry_count": total_retry_count,
            "usage_uncertain": uncertain_failure,
            "cost_usd": None,
            "cost_note": "Tarifa no fijada en el runtime; conciliar con la factura de Bedrock.",
        }
        return report, telemetry

    @staticmethod
    def _tool_result(request: dict, result: dict, *, status: str | None = None) -> dict:
        block = {
            "toolUseId": request["toolUseId"],
            "content": [{"text": tool_result_json(result)}],
        }
        if status is not None:
            block["status"] = status
        return {"toolResult": block}

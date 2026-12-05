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
        "evidence_refs": [],
        "unknowns": [reason[:160]],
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


class BedrockAgentRunner:
    """Run one role with a strict tool allowlist and at most two tool round-trips."""

    def __init__(self, client, *, assignments: dict[str, str] | None = None):
        self.client = client
        self.assignments = model_assignments(assignments)

    def run(self, agent_id: str, context: dict, toolbox: ReadOnlyToolbox) -> tuple[dict, dict]:
        if agent_id not in AGENT_BY_ID:
            raise ValueError("Unknown BBA agent.")
        agent = AGENT_BY_ID[agent_id]
        model_id = self.assignments[agent_id]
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
        report_tool = agent_report_tool_config(
            strict=model_id in {MODEL_GPT_OSS_120B, MODEL_GPT_OSS_20B}
        )["tools"][0]
        usage_total = {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0}
        tool_calls = 0
        evidence_tool_calls = 0
        rejected_tool_batches = 0
        request_ids = []
        request_count = 0
        response_count = 0
        started = time.monotonic()

        try:
            for turn in range(MAX_MODEL_TURNS):
                request_count += 1
                response = self.client.converse(
                    modelId=model_id,
                    system=[{"text": system_prompt(agent, context["run_id"])}],
                    messages=messages,
                    inferenceConfig={"maxTokens": MAX_OUTPUT_TOKENS},
                    toolConfig=(
                        {**tool_config, "toolChoice": {"any": {}}}
                        if turn == 0 else
                        {
                            "tools": tool_config["tools"] + [report_tool],
                            "toolChoice": {"any": {}},
                        }
                        if turn == 1 else
                        {
                            "tools": [report_tool],
                            "toolChoice": {"tool": {"name": "submit_agent_report"}},
                        }
                    ),
                    **(
                        {"additionalModelRequestFields": {"reasoning_effort": REASONING_EFFORT}}
                        if model_id in {MODEL_GPT_OSS_120B, MODEL_GPT_OSS_20B}
                        else {}
                    ),
                )
                response_count += 1
                turn_usage = _usage(response)
                for key in usage_total:
                    usage_total[key] += turn_usage[key]
                request_id = response.get("ResponseMetadata", {}).get("RequestId")
                if isinstance(request_id, str) and request_id:
                    request_ids.append(request_id)
                stop_reason = response.get("stopReason")
                message = response.get("output", {}).get("message")
                if not isinstance(message, dict) or not isinstance(message.get("content"), list):
                    raise ValueError("bedrock-response-invalid")
                if stop_reason != "tool_use":
                    report = _parse_report(
                        _text_output(message), run_id=context["run_id"],
                        agent_id=agent_id, known_refs=known_refs,
                    )
                    report["evidence_refs"] = [
                        alias_map.get(ref, ref) for ref in report["evidence_refs"]
                    ]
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
                    if len(requests) == 1 and turn > 0:
                        tool_calls += 1
                        if tool_calls > MAX_TOTAL_TOOL_CALLS:
                            raise ValueError("agent-tool-call-limit")
                        report = validate_agent_output(
                            report_requests[0].get("input"),
                            run_id=context["run_id"],
                            agent_id=agent_id,
                            known_refs=known_refs,
                        )
                        report["evidence_refs"] = [
                            alias_map.get(ref, ref) for ref in report["evidence_refs"]
                        ]
                        report["runtime_status"] = "completed"
                        break

                    if rejected_tool_batches >= 1 or turn + 1 >= MAX_MODEL_TURNS:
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
                    if evidence_valid:
                        for request in evidence_requests:
                            result = toolbox.execute(
                                request["name"], request["input"],
                                allowed_tools=agent.allowed_tools,
                            )
                            results.append(self._tool_result(request, result))
                        evidence_tool_calls += len(evidence_requests)
                        tool_calls += len(evidence_requests)
                    else:
                        results.extend(
                            self._tool_result(request, {
                                "error": "tool-request-rejected",
                                "instruction": "Use only the exact allowlisted read-only tools.",
                            }, status="error")
                            for request in evidence_requests
                        )
                    results.extend(
                        self._tool_result(request, {
                            "error": "report-tool-must-be-requested-alone",
                            "instruction": "Submit the final report in a separate tool call.",
                        }, status="error")
                        for request in report_requests
                    )
                    rejected_tool_batches += 1
                    messages.append(message)
                    messages.append({"role": "user", "content": results})
                    continue
                if turn + 1 >= MAX_MODEL_TURNS:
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
            code = (
                exc.reason_code if isinstance(exc, AgentRunError)
                else getattr(exc, "response", {}).get("Error", {}).get("Code")
                if isinstance(getattr(exc, "response", None), dict)
                else str(exc) if isinstance(exc, ValueError)
                else "agent-execution-failed"
            )
            if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", code):
                code = "agent-execution-failed"
            error_telemetry = {
                "agent_id": agent_id,
                "model_id": model_id,
                "status": "blocked",
                "request_count": request_count,
                "tool_call_count": tool_calls,
                "input_tokens": usage_total["inputTokens"],
                "output_tokens": usage_total["outputTokens"],
                "total_tokens": usage_total["totalTokens"],
                "usage_uncertain": request_count > response_count,
                "request_ids": request_ids,
                "cost_usd": None,
            }
            raise AgentRunError("bedrock-" + code if code[:1].isupper() else code, error_telemetry) from None

        elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
        telemetry = {
            "agent_id": agent_id,
            "model_id": model_id,
            "status": "completed",
            "request_count": request_count,
            "tool_call_count": tool_calls,
            "input_tokens": usage_total["inputTokens"],
            "output_tokens": usage_total["outputTokens"],
            "total_tokens": usage_total["totalTokens"],
            "elapsed_ms": elapsed_ms,
            "request_ids": request_ids,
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

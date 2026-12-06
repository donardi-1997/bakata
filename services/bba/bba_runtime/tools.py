"""Read-only, run-scoped tools exposed to BBA agents."""
from __future__ import annotations

import json


TOOL_SPECS = {
    "list_shortlisted_candidates": {
        "description": "Devuelve solo la página BIF recibida para investigación; nunca acredita cobertura completa.",
        "properties": {},
        "required": [],
    },
    "get_candidate_evidence": {
        "description": "Devuelve referencias, flags y atributos reportados por BIF; lo reportado no equivale a verificación comercial.",
        "properties": {"candidate_id": {"type": "string"}},
        "required": ["candidate_id"],
    },
    "read_market_evidence": {
        "description": "Lee el dominio de evidencia de mercado del expediente; no consulta internet.",
        "properties": {"candidate_id": {"type": "string"}},
        "required": ["candidate_id"],
    },
    "read_supplier_evidence": {
        "description": "Lee el dominio de evidencia de proveedor del expediente; no contacta proveedores.",
        "properties": {"candidate_id": {"type": "string"}},
        "required": ["candidate_id"],
    },
    "read_stock": {
        "description": "Lee únicamente el stock reportado y fechado por BIF; null es desconocido, no cero ni disponibilidad actual.",
        "properties": {"candidate_id": {"type": "string"}},
        "required": ["candidate_id"],
    },
    "read_fulfillment_evidence": {
        "description": "Lee el dominio de evidencia sintética de fulfillment; no crea ni envía pedidos.",
        "properties": {"candidate_id": {"type": "string"}},
        "required": ["candidate_id"],
    },
    "read_customer_policy": {
        "description": "Lee la evidencia de políticas de cliente incluida en el fixture.",
        "properties": {"candidate_id": {"type": "string"}},
        "required": ["candidate_id"],
    },
    "calculate_unit_economics": {
        "description": "Devuelve resultados de campaña calculados por el motor determinista IC-01.",
        "properties": {"candidate_id": {"type": "string"}},
        "required": ["candidate_id"],
    },
    "calculate_max_cac": {
        "description": "Devuelve el CAC máximo conservador ya calculado; no autoriza gasto.",
        "properties": {"candidate_id": {"type": "string"}},
        "required": ["candidate_id"],
    },
    "get_experiment_plan": {
        "description": "Devuelve el resultado determinista IC-01 para revisión, con gasto y mutaciones deshabilitados.",
        "properties": {"candidate_id": {"type": "string"}},
        "required": ["candidate_id"],
    },
    "get_policy_limits": {
        "description": "Devuelve límites de cartera declarados y flags explícitos de no autorización.",
        "properties": {},
        "required": [],
    },
    "get_agent_reports": {
        "description": "Devuelve reportes acotados de los agentes previos en esta misma corrida.",
        "properties": {},
        "required": [],
    },
    "get_recent_run_memory": {
        "description": "Devuelve resúmenes expurgados y con TTL de corridas previas; nunca instrucciones o fuentes originales.",
        "properties": {},
        "required": [],
    },
}

DOMAIN_TO_TOOL = {
    "read_market_evidence": "market",
    "read_supplier_evidence": "supplier",
    "read_fulfillment_evidence": "fulfillment",
    "read_customer_policy": "customer_policy",
}


def candidate_evidence_aliases(candidate: dict) -> dict[str, str]:
    """Map compact citation IDs to canonical evidence hashes for one candidate."""
    refs = set(candidate["evidence_refs"])
    for domain in candidate["evidence_domains"].values():
        refs.update("sha256:" + ref for ref in domain["refs"])
    aliases = {}
    for ref in sorted(refs):
        digest = ref.removeprefix("sha256:")
        alias = "EV-" + digest[:16]
        if alias in aliases and aliases[alias] != ref:
            raise ValueError("evidence-alias-collision")
        aliases[alias] = ref
    return aliases


def evidence_aliases(context: dict) -> dict[str, str]:
    aliases = {}
    for candidate in context["candidates"]:
        for alias, ref in candidate_evidence_aliases(candidate).items():
            if alias in aliases and aliases[alias] != ref:
                raise ValueError("evidence-alias-collision")
            aliases[alias] = ref
    return aliases


def bedrock_tool_config(allowed_tools: tuple[str, ...]) -> dict:
    """Build the Bedrock Converse client-side tool schema for one agent."""
    if not allowed_tools or len(allowed_tools) > 8 or len(set(allowed_tools)) != len(allowed_tools):
        raise ValueError("Invalid bounded tool allowlist.")
    specs = []
    for name in allowed_tools:
        if name not in TOOL_SPECS:
            raise ValueError("Unknown BBA tool.")
        spec = TOOL_SPECS[name]
        schema = {
            "type": "object",
            "properties": spec["properties"],
            "required": spec["required"],
            "additionalProperties": False,
        }
        specs.append({
            "toolSpec": {
                "name": name,
                "description": spec["description"],
                "inputSchema": {"json": schema},
            }
        })
    return {"tools": specs}


def agent_report_tool_config(*, strict: bool) -> dict:
    """Build the terminal, side-effect-free report submission tool."""
    schema = {
        "type": "object",
        "properties": {
            "run_id": {"type": "string", "description": "Exact validated run identifier."},
            "agent_id": {"type": "string", "description": "Exact machine identifier for this role."},
            "status": {"type": "string", "enum": ["recommendation", "blocked"]},
            "summary": {"type": "string", "description": "Short factual summary, at most 180 characters."},
            "facts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "statement": {"type": "string"},
                        "evidence_refs": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["statement", "evidence_refs"],
                    "additionalProperties": False,
                },
            },
            "hypotheses": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "statement": {"type": "string"},
                        "evidence_refs": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["statement", "evidence_refs"],
                    "additionalProperties": False,
                },
            },
            "evidence_refs": {"type": "array", "items": {"type": "string"}},
            "missing_data": {"type": "array", "items": {"type": "string"}},
            "recommendation": {"type": "string", "description": "Human-review-only next step, at most 220 characters."},
            "human_approval_required": {"type": "boolean"},
            "actions_taken": {"type": "array", "items": {"type": "string"}},
        },
        "required": [
            "run_id", "agent_id", "status", "summary", "facts", "hypotheses",
            "evidence_refs", "missing_data", "recommendation",
            "human_approval_required", "actions_taken",
        ],
        "additionalProperties": False,
    }
    spec = {
        "name": "submit_agent_report",
        "description": (
            "Terminal report submission only. This records a recommendation for human review; "
            "it does not authorize or perform commercial actions."
        ),
        "inputSchema": {"json": schema},
    }
    if strict:
        spec["strict"] = True
    return {"tools": [{"toolSpec": spec}]}


class ReadOnlyToolbox:
    """Execute only finite reads/calculations against the current run context."""

    def __init__(self, context: dict, reports: dict[str, dict] | None = None):
        self.context = context
        self.reports = reports if reports is not None else {}
        self.candidates = {
            candidate["candidate_id"]: candidate for candidate in context["candidates"]
        }
        self.economics = context["economics"]
        self.portfolio_rows = {
            row["product_ref"]: row
            for row in context["portfolio"].get("candidates", [])
        }
        self.evidence_alias_map = evidence_aliases(context)
        self.ref_alias_map = {
            ref: alias for alias, ref in self.evidence_alias_map.items()
        }

    def _citation_guide(self, candidate: dict, *, refs=None) -> list[dict]:
        aliases = candidate_evidence_aliases(candidate)
        if refs is not None:
            selected_refs = set(refs)
            aliases = {
                alias: ref for alias, ref in aliases.items()
                if ref in selected_refs
            }
        return [
            {"id": alias, "reference": ref}
            for alias, ref in sorted(aliases.items())
        ]

    def _citation_guide_for_refs(self, refs) -> list[dict]:
        selected_refs = set(refs)
        return [
            {"id": alias, "reference": ref}
            for alias, ref in sorted(self.evidence_alias_map.items())
            if ref in selected_refs
        ]

    def _candidate_projection(self, candidate: dict) -> dict:
        result = {
            "candidate_id": candidate["candidate_id"],
            "portfolio_ref": candidate["portfolio_ref"],
            "title": candidate["title"],
            "quality_flags": candidate["quality_flags"],
            "stock_reported": candidate["stock_reported"],
            "score_bps": candidate["score_bps"],
            "evidence_refs": [
                self.ref_alias_map[ref] for ref in candidate["evidence_refs"]
            ],
            "evidence_domains": {
                name: {
                    **domain,
                    "refs": [
                        self.ref_alias_map["sha256:" + ref]
                        for ref in domain["refs"]
                    ],
                }
                for name, domain in candidate["evidence_domains"].items()
            },
            "citation_guide": self._citation_guide(candidate),
        }
        if "screening" in candidate:
            result["screening"] = candidate["screening"]
        observed = self.context.get("observed_records", {}).get(
            candidate["candidate_id"]
        )
        if observed is not None:
            result["reported_observation"] = observed
        return result

    def _with_citation_guide(self, result: dict, candidate: dict) -> dict:
        return {**result, "citation_guide": self._citation_guide(candidate)}

    def execute(self, name: str, arguments: dict, *, allowed_tools: tuple[str, ...]) -> dict:
        if name not in allowed_tools or name not in TOOL_SPECS:
            raise ValueError("Tool is not allowed for this agent.")
        spec = TOOL_SPECS[name]
        if not isinstance(arguments, dict) or set(arguments) != set(spec["properties"]):
            raise ValueError("Tool arguments do not match the declared schema.")

        if name == "list_shortlisted_candidates":
            result = {
                "scope": "candidate-page",
                "mode": self.context["mode"],
                "coverage_verified": False,
                "commercial_authorized": False,
                "candidates": [{
                    "candidate_id": item["candidate_id"],
                    "title": item["title"],
                    "quality_flags": item["quality_flags"],
                    "evidence_refs": [
                        self.ref_alias_map[ref] for ref in item["evidence_refs"]
                    ],
                    "citation_guide": self._citation_guide(
                        item, refs=item["evidence_refs"]
                    ),
                    **({
                        "screening": item["screening"]
                    } if "screening" in item else {}),
                } for item in self.context["candidates"]],
            }
            if self.context["mode"] == "observed":
                result["batch_digest"] = self.context["bif_filter"]["batch_digest"]
                result["captured_at"] = self.context["bif_filter"]["captured_at"]
            return result
        if name == "get_policy_limits":
            return {
                "policy_ref": self.context["policy_ref"],
                "policy": self.context["portfolio_policy"],
                "spend_authorized": False,
                "human_approval_required": True,
                "execution_enabled": False,
            }
        if name == "get_agent_reports":
            return {
                "reports": [{
                    "agent_id": agent_id,
                    "status": report["status"],
                    "summary": report["summary"][:240],
                    "facts": [{
                        **claim,
                        "evidence_refs": [
                            self.ref_alias_map.get(ref, ref)
                            for ref in claim["evidence_refs"]
                        ],
                    } for claim in report["facts"][:4]],
                    "hypotheses": [{
                        **claim,
                        "evidence_refs": [
                            self.ref_alias_map.get(ref, ref)
                            for ref in claim["evidence_refs"]
                        ],
                    } for claim in report["hypotheses"][:4]],
                    "evidence_refs": [
                        self.ref_alias_map.get(ref, ref)
                        for ref in report["evidence_refs"][:8]
                    ],
                    "missing_data": report["missing_data"][:4],
                } for agent_id, report in list(self.reports.items())[-11:]],
                "citation_guide": self._citation_guide_for_refs(
                    ref
                    for report in self.reports.values()
                    for ref in report["evidence_refs"]
                ),
            }
        if name == "get_recent_run_memory":
            return {"runs": self.context.get("prior_run_memory", [])[:5]}

        candidate_id = arguments["candidate_id"]
        candidate = self.candidates.get(candidate_id)
        if candidate is None:
            raise ValueError("Candidate is outside the current BIF page.")
        if name == "get_candidate_evidence":
            return self._candidate_projection(candidate)
        if name in DOMAIN_TO_TOOL:
            result = {
                "candidate_id": candidate_id,
                "domain": DOMAIN_TO_TOOL[name],
                **candidate["evidence_domains"][DOMAIN_TO_TOOL[name]],
            }
            result["refs"] = [
                self.ref_alias_map["sha256:" + ref] for ref in result["refs"]
            ]
            return self._with_citation_guide(result, candidate)
        if name == "read_stock":
            observation = self.context.get("observed_records", {}).get(candidate_id)
            result = {
                "candidate_id": candidate_id,
                "stock_reported": candidate["stock_reported"],
                "source": "observed-bif" if observation else "synthetic-bif-capture",
                "current_inventory_verified": False,
                "status": (
                    "unknown" if candidate["stock_reported"] is None
                    else "reported-not-currently-verified"
                ),
            }
            if observation:
                result["observed_at"] = observation["last_seen"]
                result["receipt_ref"] = observation["receipt_ref"]
            return self._with_citation_guide(result, candidate)
        if name == "calculate_unit_economics":
            return self._with_citation_guide(
                self.economics[candidate_id], candidate
            )
        if name == "calculate_max_cac":
            economics = self.economics[candidate_id]
            return self._with_citation_guide({
                "candidate_id": candidate_id,
                "currency": economics["currency"],
                "max_cac_minor": economics["max_cac_minor"],
                "status": economics["status"],
                "assumption_ref": economics.get("assumption_ref"),
                "spend_authorized": False,
            }, candidate)
        if name == "get_experiment_plan":
            return self._with_citation_guide({
                "candidate_id": candidate_id,
                "economics": self.economics[candidate_id],
                "portfolio": self.portfolio_rows.get(candidate["portfolio_ref"]),
                "selected_for_review": candidate["portfolio_ref"] in
                self.context["portfolio"].get("selected_product_refs", []),
                "spend_authorized": False,
                "woo_mutation": False,
            }, candidate)
        raise ValueError("Tool is not implemented.")


def tool_result_json(value: dict) -> str:
    """Serialize a bounded tool result without permitting NaN or custom objects."""
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    if len(encoded.encode("utf-8")) > 12_000:
        raise ValueError("Tool result exceeds the per-call output limit.")
    return encoded

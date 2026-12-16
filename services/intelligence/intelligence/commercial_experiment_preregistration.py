"""Offline pre-registration of a bounded commercial experiment.

Freezes the existing commercial experiment plan next to its Stage-2
binding, requested budget, stopping vocabulary and required evidence before
launch. Pure validation and normalization: no I/O, clock, network or
randomness. Every authorization flag stays false; the digest is a
consistency reference, not a signature or a trusted timestamp.
"""
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from .campaign_economics import MAX_MINOR
from .commercial_experiment import METRICS, plan as experiment_plan
from .experiment_learning import day
from .references import ref

SCHEMA = "bakata-commercial-experiment-preregistration-v1"
MODE = "offline-preregistration"
DIGEST_FIELD = "pre_registration_sha256"
MAX_DOCUMENT_BYTES = 65536
DOCUMENT_FIELDS = (
    "schema", "mode", "pre_registration_ref", "registered_on", "operator_ref",
    "stage2_binding", "plan", "window", "budget", "expected_metrics",
    "stopping", "required_evidence", "evidence_authenticated",
    "spend_authorized", "execution_authorized", "publication_authorized",
    "commercial_authorized",
)
BINDING_FIELDS = ("identity", "prequal_evaluation_id", "population_sha256",
                  "stage2_config_sha256", "pareto_layer")
WINDOW_FIELDS = ("starts_on", "ends_on")
BUDGET_FIELDS = ("policy_ref", "requested_direct_spend_minor", "requested_loss_minor")
AUTHORIZATION_FIELDS = ("evidence_authenticated", "spend_authorized",
                        "execution_authorized", "publication_authorized",
                        "commercial_authorized")
STOP_RULES = ("stop-loss", "stop-spend", "stop-window", "insufficient-data",
              "review", "success", "continue")
DECISIONS = ("stop", "review", "continue")
EVIDENCE = ("bakata-sales-orders-v1", "bakata-commercial-outcome-v1",
            "marketing-attribution-v1", "marketing-metrics-v1",
            "experiment-evidence-v1")
MANDATORY_EVIDENCE = EVIDENCE[:2]
DENIED_KEYS = frozenset((
    "campaign", "provider", "account", "credential", "secret", "token",
    "url", "pixel", "checkout", "order_id", "customer", "email", "phone",
    "address",
))
_HASH64 = re.compile(r"[0-9a-f]{64}")


def _exact(value, names, message):
    if not isinstance(value, dict) or set(value) != set(names):
        raise ValueError(message)


def _integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("Invalid bounded integer")
    return value


def _sha256(value):
    if not isinstance(value, str) or _HASH64.fullmatch(value) is None:
        raise ValueError("Expected lowercase SHA-256")
    return value


def _scan(value):
    """Recursively reject denylisted keys and any URL-looking string."""
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("JSON object keys must be strings")
            if key.casefold() in DENIED_KEYS:
                raise ValueError("Denied commercial, provider or personal field")
            _scan(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _scan(item)
    elif isinstance(value, str):
        lowered = value.casefold()
        if "http://" in lowered or "https://" in lowered:
            raise ValueError("URLs are not allowed in a pre-registration")


def _binding(raw):
    _exact(raw, BINDING_FIELDS, "Invalid stage-2 binding")
    layer = raw["pareto_layer"]
    if type(layer) is not int or layer < 1:
        raise ValueError("Pareto layer must be a positive integer")
    return {
        "identity": _sha256(raw["identity"]),
        "prequal_evaluation_id": _sha256(raw["prequal_evaluation_id"]),
        "population_sha256": _sha256(raw["population_sha256"]),
        "stage2_config_sha256": _sha256(raw["stage2_config_sha256"]),
        "pareto_layer": layer,
    }


def _window(raw, registered, today, plan_value):
    _exact(raw, WINDOW_FIELDS, "Invalid pre-registration window")
    starts, ends = day(raw["starts_on"]), day(raw["ends_on"])
    if not starts < ends or ends - starts > timedelta(days=90):
        raise ValueError("Invalid pre-registration window")
    if not registered <= today < starts:
        raise ValueError("Pre-registration must precede the experiment window")
    started = datetime.fromtimestamp(plan_value["started_at"], timezone.utc).date()
    if not starts <= started < ends:
        raise ValueError("Plan start must fall inside the pre-registration window")
    return {"starts_on": starts.isoformat(), "ends_on": ends.isoformat()}


def _budget(raw, plan_value):
    _exact(raw, BUDGET_FIELDS, "Invalid pre-registration budget")
    ref(raw["policy_ref"])
    direct = _integer(raw["requested_direct_spend_minor"], 0, MAX_MINOR)
    loss = _integer(raw["requested_loss_minor"], 0, MAX_MINOR)
    if direct > plan_value["max_spend_minor"] or loss > plan_value["max_loss_minor"]:
        raise ValueError("Requested budget exceeds the experiment caps")
    return {"policy_ref": raw["policy_ref"], "requested_direct_spend_minor": direct,
            "requested_loss_minor": loss}


def _metrics(raw, success_metric):
    if (not isinstance(raw, list) or not 1 <= len(raw) <= len(METRICS)
            or any(not isinstance(metric, str) or metric not in METRICS for metric in raw)
            or len(set(raw)) != len(raw)):
        raise ValueError("Invalid expected metrics")
    if success_metric not in raw:
        raise ValueError("Expected metrics must include the plan success metric")
    return [metric for metric in METRICS if metric in raw]


def _stopping(raw):
    _exact(raw, STOP_RULES, "Invalid stopping rules")
    if any(raw[rule] not in DECISIONS for rule in STOP_RULES):
        raise ValueError("Invalid stopping rules")
    if any(raw[rule] != "stop" for rule in ("stop-loss", "stop-spend", "stop-window")):
        raise ValueError("Stop rules must always stop")
    if raw["success"] != "review" or raw["continue"] != "continue":
        raise ValueError("Invalid stopping rules")
    if any(raw[rule] not in ("review", "stop") for rule in ("insufficient-data", "review")):
        raise ValueError("Invalid stopping rules")
    return {rule: raw[rule] for rule in STOP_RULES}


def _evidence(raw):
    if (not isinstance(raw, list) or not 1 <= len(raw) <= 8
            or any(not isinstance(item, str) or item not in EVIDENCE for item in raw)
            or len(set(raw)) != len(raw)):
        raise ValueError("Invalid required evidence")
    chosen = set(raw)
    if not set(MANDATORY_EVIDENCE) <= chosen:
        raise ValueError("Sales orders and commercial outcome evidence are required")
    if (("marketing-attribution-v1" in chosen)
            != ("marketing-metrics-v1" in chosen)):
        raise ValueError("Attribution and metrics evidence must be requested together")
    return [item for item in EVIDENCE if item in chosen]


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False)


def report(data: dict, *, today: str) -> dict:
    """Validate and normalize one pre-registration; return it with its digest.

    ``today`` is the caller-supplied UTC date. The document must be
    registered on or before it and the experiment window must start after
    it. Nothing is persisted, authenticated or authorized here.
    """
    if not isinstance(data, dict):
        raise ValueError("Unexpected pre-registration document")
    try:
        _scan(data)
    except RecursionError:
        raise ValueError("Pre-registration input is too deeply nested") from None
    if set(data) != set(DOCUMENT_FIELDS):
        raise ValueError("Unexpected pre-registration document")
    if data["schema"] != SCHEMA or data["mode"] != MODE:
        raise ValueError("Unsupported pre-registration schema or mode")
    registered = day(data["registered_on"])
    reference = day(today)
    ref(data["pre_registration_ref"])
    ref(data["operator_ref"])
    binding = _binding(data["stage2_binding"])
    plan_value = experiment_plan(data["plan"])
    window = _window(data["window"], registered, reference, plan_value)
    budget = _budget(data["budget"], plan_value)
    metrics = _metrics(data["expected_metrics"], plan_value["success_metric"])
    stopping = _stopping(data["stopping"])
    evidence = _evidence(data["required_evidence"])
    if any(data[flag] is not False for flag in AUTHORIZATION_FIELDS):
        raise ValueError("Authorization flags must be exactly false")
    document = {
        "schema": SCHEMA,
        "mode": MODE,
        "pre_registration_ref": data["pre_registration_ref"],
        "registered_on": registered.isoformat(),
        "operator_ref": data["operator_ref"],
        "stage2_binding": binding,
        "plan": dict(plan_value),
        "window": window,
        "budget": budget,
        "expected_metrics": metrics,
        "stopping": stopping,
        "required_evidence": evidence,
        "evidence_authenticated": False,
        "spend_authorized": False,
        "execution_authorized": False,
        "publication_authorized": False,
        "commercial_authorized": False,
    }
    canonical = _canonical(document)
    if len(canonical.encode("ascii")) > MAX_DOCUMENT_BYTES:
        raise ValueError("Pre-registration document exceeds the size limit")
    return {**document, DIGEST_FIELD: hashlib.sha256(canonical.encode("ascii")).hexdigest()}

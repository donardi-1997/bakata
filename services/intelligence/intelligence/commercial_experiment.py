"""Bounded, measurable and reversible commercial experiment contract.

Plans carry explicit success metrics, stop rules and a rollback reference.
Decisions explain themselves and never execute an action or authorize
commerce. Reconciled outcomes may be cross-checked with the learning profile.
"""
import re

SCHEMA = "bakata-commercial-experiment-v1"
OUTCOME_SCHEMA = "bakata-commercial-outcome-v1"
DECISION_SCHEMA = "bakata-commercial-experiment-decision-v1"
METRICS = ("margin_bps", "contribution_minor", "retention_bps", "cpa_minor")
PLAN_FIELDS = ("schema", "experiment_ref", "product_ref", "hypothesis", "success_metric",
               "success_threshold", "max_orders", "max_spend_minor", "max_loss_minor",
               "max_days", "min_samples", "started_at", "rollback_ref", "evidence_ref",
               "reversible")
OUTCOME_FIELDS = ("schema", "experiment_ref", "as_of", "orders", "retained",
                  "revenue_minor", "spend_minor", "contribution_minor", "cpa_minor",
                  "reconciled")
MAX_MINOR = 10**13
REF = re.compile(r"[A-Za-z0-9._:-]{1,128}")


def _ref(value):
    return isinstance(value, str) and REF.fullmatch(value) is not None


def _epoch(value):
    return type(value) is int and 0 < value < 4102444800


def _bounded(value, maximum, *, signed=False):
    return (type(value) is int and (signed and -maximum <= value <= maximum
                                   or not signed and 0 <= value <= maximum))


def plan(data):
    """Validate a bounded plan; non-reversible experiments are rejected."""
    if not isinstance(data, dict) or set(data) != set(PLAN_FIELDS) or data.get("schema") != SCHEMA:
        raise ValueError("Unexpected commercial experiment plan")
    if (not _ref(data["experiment_ref"]) or not _ref(data["product_ref"])
            or not _ref(data["rollback_ref"]) or not _ref(data["evidence_ref"])
            or not isinstance(data["hypothesis"], str) or not 1 <= len(data["hypothesis"]) <= 280
            or any(ord(char) < 32 or ord(char) == 127 for char in data["hypothesis"])
            or data["success_metric"] not in METRICS
            or not _epoch(data["started_at"])
            or data["reversible"] is not True
            or not _bounded(data["max_orders"], 1000000) or data["max_orders"] < 1
            or not _bounded(data["max_spend_minor"], MAX_MINOR)
            or not _bounded(data["max_loss_minor"], MAX_MINOR)
            or type(data["max_days"]) is not int or not 1 <= data["max_days"] <= 30
            or type(data["min_samples"]) is not int
            or not 1 <= data["min_samples"] <= data["max_orders"]):
        raise ValueError("Invalid commercial experiment plan")
    if data["success_metric"] == "cpa_minor":
        valid = _bounded(data["success_threshold"], MAX_MINOR)
    elif data["success_metric"] in ("margin_bps", "retention_bps"):
        valid = _bounded(data["success_threshold"], 10000)
    else:
        valid = _bounded(data["success_threshold"], MAX_MINOR, signed=True)
    if not valid:
        raise ValueError("Invalid success threshold")
    return data


def outcome(data):
    if not isinstance(data, dict) or set(data) != set(OUTCOME_FIELDS) or \
            data.get("schema") != OUTCOME_SCHEMA:
        raise ValueError("Unexpected commercial outcome")
    if (not _ref(data["experiment_ref"]) or not _epoch(data["as_of"])
            or not _bounded(data["orders"], 1000000)
            or not _bounded(data["retained"], data["orders"])
            or not _bounded(data["revenue_minor"], MAX_MINOR)
            or not _bounded(data["spend_minor"], MAX_MINOR)
            or not _bounded(data["contribution_minor"], MAX_MINOR, signed=True)
            or not (data["cpa_minor"] is None or _bounded(data["cpa_minor"], MAX_MINOR))
            or data["reconciled"] is not True):
        raise ValueError("Invalid commercial outcome")
    return data


def _learning(profile):
    """Reuse the learning profile's signals; no weights are changed here."""
    if profile is None:
        return ()
    if (not isinstance(profile, dict) or profile.get("schema") != "bakata-learning-profile-v1"
            or not isinstance(profile.get("signals"), list)
            or any(not isinstance(signal, str) for signal in profile["signals"])
            or profile.get("auto_policy_change") is not False
            or profile.get("weights_changed") is not False
            or profile.get("commercial_authorized") is not False):
        raise ValueError("Unexpected learning profile")
    return tuple(profile["signals"])


def decide(plan_value, outcome_value, learning_value=None, *, now):
    """Explainable decision; never executes the rollback or spends money."""
    reviewed = plan(plan_value)
    measured = outcome(outcome_value)
    signals = _learning(learning_value)
    if not _epoch(now) or measured["experiment_ref"] != reviewed["experiment_ref"]:
        raise ValueError("Outcome does not belong to this experiment")
    if measured["as_of"] > now:
        raise ValueError("Future outcome")
    orders, retained = measured["orders"], measured["retained"]
    metrics = {
        "margin_bps": (measured["contribution_minor"]*10000//measured["revenue_minor"]
                       if measured["revenue_minor"] > 0 else None),
        "contribution_minor": measured["contribution_minor"],
        "retention_bps": retained*10000//orders if orders > 0 else None,
        "cpa_minor": measured["cpa_minor"],
    }
    observed = metrics[reviewed["success_metric"]]
    if reviewed["success_metric"] == "cpa_minor":
        succeeded = observed is not None and observed <= reviewed["success_threshold"]
    else:
        succeeded = observed is not None and observed >= reviewed["success_threshold"]
    reasons = []
    if now-reviewed["started_at"] > reviewed["max_days"]*86400:
        reasons.append("window-exceeded")
    if measured["contribution_minor"] <= -reviewed["max_loss_minor"]:
        reasons.append("loss-cap-exceeded")
    if measured["spend_minor"] > reviewed["max_spend_minor"]:
        reasons.append("spend-cap-exceeded")
    if "stress-plan-breached" in signals or "loss-cap-breached" in signals:
        reasons.append("learning-loss-breach")
    if "advertising-overrun" in signals:
        reasons.append("learning-advertising-overrun")
    if "net-error-outside-tolerance" in signals:
        reasons.append("learning-net-error")
    if orders < reviewed["min_samples"]:
        reasons.append("samples-below-minimum")
    elif succeeded:
        reasons.append("success-metric-reached")
    if not reasons:
        reasons.append("no-stop-condition")
    if "loss-cap-exceeded" in reasons or "learning-loss-breach" in reasons:
        decision = "stop-loss"
    elif "spend-cap-exceeded" in reasons:
        decision = "stop-spend"
    elif "window-exceeded" in reasons:
        decision = "stop-window"
    elif "samples-below-minimum" in reasons:
        decision = "insufficient-data"
    elif any(reason.startswith("learning-") for reason in reasons):
        decision = "review"
    elif succeeded:
        decision = "success"
    else:
        decision = "continue"
    return {"schema": DECISION_SCHEMA, "experiment_ref": reviewed["experiment_ref"],
            "as_of": now, "decision": decision, "reasons": reasons,
            "metrics": {**metrics, "success_metric": reviewed["success_metric"],
                        "success_threshold": reviewed["success_threshold"],
                        "orders": orders, "min_samples": reviewed["min_samples"]},
            "rollback_ref": reviewed["rollback_ref"] if decision.startswith("stop") else None,
            "auto_action": False, "commercial_authorized": False}

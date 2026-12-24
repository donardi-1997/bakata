"""Checkpoint labeling and final disposition of a commercial experiment.

This is a thin, pure policy layer over commercial_experiment.decide():
the decision itself is never recomputed here, but the decision object is
validated strictly (exact shape, reason vocabulary and decision/reason
coherence) so a forged dict cannot be blessed as a real decision.

It keeps the anti-peeking rule explicit (a favorable interim is never a
success) and classifies the closing disposition from already validated
facts. It never launches campaigns, never authorizes commerce and never
extends a window after results were seen.
"""
from .commercial_experiment import DECISION_SCHEMA, METRICS, REF

CHECKPOINT_KINDS = ("safety", "interim", "final")

DECISIONS = ("stop-loss", "stop-spend", "stop-window", "insufficient-data",
             "review", "success", "continue")

DISPOSITIONS = ("success-review", "inconclusive", "stopped-loss",
                "stopped-spend", "stopped-window", "stopped-operator",
                "invalid-evidence")

# Exact decision object emitted by commercial_experiment.decide().
DECISION_FIELDS = ("schema", "experiment_ref", "as_of", "decision", "reasons",
                   "metrics", "rollback_ref", "auto_action", "commercial_authorized")

# Exact reason vocabulary emitted by decide().
REASONS = ("window-exceeded", "loss-cap-exceeded", "spend-cap-exceeded",
           "learning-loss-breach", "learning-advertising-overrun",
           "learning-net-error", "samples-below-minimum",
           "success-metric-reached", "no-stop-condition")

# Exact metrics object emitted by decide().
METRICS_FIELDS = ("margin_bps", "contribution_minor", "retention_bps",
                  "cpa_minor", "success_metric", "success_threshold",
                  "orders", "min_samples")

_STOP_DISPOSITION = {
    "stop-loss": "stopped-loss",
    "stop-spend": "stopped-spend",
    "stop-window": "stopped-window",
}

# Minimum reason each terminal decision must carry, and reasons it must not.
_REQUIRED_REASON = {
    "stop-loss": ("loss-cap-exceeded", "learning-loss-breach"),
    "stop-spend": ("spend-cap-exceeded",),
    "stop-window": ("window-exceeded",),
    "insufficient-data": ("samples-below-minimum",),
    "success": ("success-metric-reached",),
    "review": ("learning-loss-breach", "learning-advertising-overrun", "learning-net-error"),
    "continue": ("no-stop-condition",),
}
_FORBIDDEN_REASONS = {
    "success": ("loss-cap-exceeded", "spend-cap-exceeded", "window-exceeded",
                "learning-loss-breach", "learning-advertising-overrun",
                "learning-net-error", "samples-below-minimum"),
}


def _decision(value):
    if not isinstance(value, dict) or set(value) != set(DECISION_FIELDS):
        raise ValueError("Unexpected experiment decision")
    if value["schema"] != DECISION_SCHEMA:
        raise ValueError("Unexpected experiment decision")
    if value["decision"] not in DECISIONS:
        raise ValueError("Unknown experiment decision")
    experiment_ref = value["experiment_ref"]
    if not isinstance(experiment_ref, str) or REF.fullmatch(experiment_ref) is None:
        raise ValueError("Invalid experiment reference")
    if type(value["as_of"]) is not int or not 0 < value["as_of"] < 4102444800:
        raise ValueError("Invalid decision date")
    reasons = value["reasons"]
    if (not isinstance(reasons, list) or not 1 <= len(reasons) <= len(REASONS)
            or any(not isinstance(reason, str) or reason not in REASONS for reason in reasons)
            or len(set(reasons)) != len(reasons)):
        raise ValueError("Invalid decision reasons")
    metrics = value["metrics"]
    if not isinstance(metrics, dict) or set(metrics) != set(METRICS_FIELDS):
        raise ValueError("Invalid decision metrics")
    for key in ("margin_bps", "retention_bps", "cpa_minor"):
        if metrics[key] is not None and type(metrics[key]) is not int:
            raise ValueError("Invalid decision metrics")
    for key in ("contribution_minor", "success_threshold", "orders", "min_samples"):
        if type(metrics[key]) is not int:
            raise ValueError("Invalid decision metrics")
    if metrics["success_metric"] not in METRICS or metrics["orders"] < 0 or metrics["min_samples"] < 1:
        raise ValueError("Invalid decision metrics")
    rollback = value["rollback_ref"]
    if value["decision"].startswith("stop"):
        if not isinstance(rollback, str) or REF.fullmatch(rollback) is None:
            raise ValueError("A stop decision must carry its rollback reference")
    elif rollback is not None:
        raise ValueError("A non-stop decision carries no rollback reference")
    if value["auto_action"] is not False or value["commercial_authorized"] is not False:
        raise ValueError("A decision never authorizes commerce")
    required = _REQUIRED_REASON[value["decision"]]
    if not any(reason in reasons for reason in required):
        raise ValueError("Decision and reasons are incoherent")
    if any(reason in reasons for reason in _FORBIDDEN_REASONS.get(value["decision"], ())):
        raise ValueError("Decision and reasons are incoherent")
    # Reason sets decide() can actually emit for each non-stop decision:
    # anything else is a forged combination even if each reason exists.
    exact = {
        "continue": ["no-stop-condition"],
        "success": ["success-metric-reached"],
        "insufficient-data": ["samples-below-minimum"],
    }
    if value["decision"] in exact and reasons != exact[value["decision"]]:
        raise ValueError("Decision and reasons are incoherent")
    if value["decision"] == "review" and not all(reason.startswith("learning-") for reason in reasons):
        raise ValueError("Decision and reasons are incoherent")
    if value["decision"] == "stop-window" and any(
            reason in reasons for reason in ("loss-cap-exceeded", "spend-cap-exceeded", "learning-loss-breach")):
        raise ValueError("Decision and reasons are incoherent")
    if value["decision"] == "stop-spend" and any(
            reason in reasons for reason in ("loss-cap-exceeded", "learning-loss-breach")):
        raise ValueError("Decision and reasons are incoherent")
    return value


def _kind(value):
    if value not in CHECKPOINT_KINDS:
        raise ValueError("Unknown checkpoint kind")
    return value


def label(decision_value, *, checkpoint_kind):
    """Label one decision at one checkpoint.

    Returns ``{"checkpoint_kind", "decision", "label", "closes", "reasons"}``.
    A success can only close at the final checkpoint; at safety or interim
    checkpoints it is downgraded to ``favorable-interim`` with
    ``closes=False``. Stops always close (safety first).
    """
    decided = _decision(decision_value)
    kind = _kind(checkpoint_kind)
    decision = decided["decision"]
    closes = False
    if decision in _STOP_DISPOSITION:
        label_value = _STOP_DISPOSITION[decision]
        closes = True
    elif decision == "success":
        if kind == "final":
            label_value = "success-review"
            closes = True
        else:
            label_value = "favorable-interim"
    else:
        label_value = decision
    return {
        "checkpoint_kind": kind,
        "decision": decision,
        "label": label_value,
        "closes": closes,
        "reasons": list(decided["reasons"]),
    }


def disposition(decision_value, *, checkpoint_kind, matured, reconciled,
                evidence_valid, operator_closed=False):
    """Classify the closing disposition; never authorizes escalation.

    ``matured``/``reconciled``/``evidence_valid`` are facts already verified
    by the observation contract, so they are required (no permissive
    default). A favorable interim never becomes a success and invalid
    evidence always wins over any other reading.
    """
    if not isinstance(matured, bool) or not isinstance(reconciled, bool):
        raise ValueError("Maturity and reconciliation must be explicit booleans")
    if not isinstance(evidence_valid, bool) or not isinstance(operator_closed, bool):
        raise ValueError("Evidence and operator flags must be explicit booleans")
    labeled = label(decision_value, checkpoint_kind=checkpoint_kind)
    if not evidence_valid:
        return "invalid-evidence"
    if operator_closed:
        return "stopped-operator"
    if labeled["decision"] in _STOP_DISPOSITION:
        return _STOP_DISPOSITION[labeled["decision"]]
    if (checkpoint_kind == "final" and matured and reconciled
            and labeled["label"] == "success-review"):
        return "success-review"
    return "inconclusive"

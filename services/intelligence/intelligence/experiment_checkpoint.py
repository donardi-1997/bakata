"""Checkpoint labeling and final disposition of a commercial experiment.

This is a thin, pure policy layer over commercial_experiment.decide():
the decision itself is never recomputed here. Its only job is to keep
the anti-peeking rule explicit (a favorable interim is never a success)
and to classify the closing disposition of an experiment from already
validated facts.

It never launches campaigns, never authorizes commerce and never
extends a window after results were seen.
"""
from .commercial_experiment import DECISION_SCHEMA

CHECKPOINT_KINDS = ("safety", "interim", "final")

DECISIONS = ("stop-loss", "stop-spend", "stop-window", "insufficient-data",
             "review", "success", "continue")

DISPOSITIONS = ("success-review", "inconclusive", "stopped-loss",
                "stopped-spend", "stopped-window", "stopped-operator",
                "invalid-evidence")

_STOP_DISPOSITION = {
    "stop-loss": "stopped-loss",
    "stop-spend": "stopped-spend",
    "stop-window": "stopped-window",
}


def _decision(value):
    if not isinstance(value, dict) or value.get("schema") != DECISION_SCHEMA:
        raise ValueError("Unexpected experiment decision")
    if value.get("decision") not in DECISIONS:
        raise ValueError("Unknown experiment decision")
    reasons = value.get("reasons")
    if not isinstance(reasons, list) or not reasons or any(not isinstance(reason, str) for reason in reasons):
        raise ValueError("Invalid decision reasons")
    if value.get("auto_action") is not False or value.get("commercial_authorized") is not False:
        raise ValueError("A decision never authorizes commerce")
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
                evidence_valid=True, operator_closed=False):
    """Classify the closing disposition; never authorizes escalation.

    ``matured``/``reconciled``/``evidence_valid`` are facts already verified
    by the observation contract. A favorable interim never becomes a success
    and a missing/invalid evidence set always wins over any other reading.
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

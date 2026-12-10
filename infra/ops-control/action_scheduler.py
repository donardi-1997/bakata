"""Strict consumer of the bakata-action-scheduler-v1 aggregate.

Read-only: validates the aggregate produced by the fixed BCS PHP helper over
the authenticated SSM transport. It never enables the runner, never executes
an action and never returns hook names, arguments or personal data.

Absence of information is never rendered as zero: unknown documents keep
``None`` counts so Control can show "no disponible" instead of "0 pendientes".
"""
import datetime as dt

SCHEMA_ID = "bakata-action-scheduler-v1"
MAX_AGE_SECONDS = 900
FUTURE_TOLERANCE_SECONDS = 300
MAX_COUNT = 10 ** 8
RUNNER_STATES = ("active", "disabled", "unknown")
FIELDS = frozenset({"schema", "generated_at", "total", "pending", "past_due", "failed",
                    "runner", "policy_hold", "policy_hold_exact", "last_execution", "captured"})
UNKNOWN = {"state": "unknown", "captured": None, "total": None, "pending": None,
           "past_due": None, "failed": None, "runner": "unknown", "policy_hold": None, "policy_hold_exact": False,
           "last_execution": None, "alerts": []}


def _count(value):
    return type(value) is int and 0 <= value <= MAX_COUNT


def _now(value):
    if value is None:
        return int(dt.datetime.now(dt.timezone.utc).timestamp())
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            return None
        return int(value.timestamp())
    if type(value) is int and value > 0:
        return value
    return None


def aggregate(value, now=None):
    """Validate, bound and classify one aggregate document."""
    if type(value) is not dict or value.get("schema") != SCHEMA_ID:
        return dict(UNKNOWN)
    if set(value) - FIELDS:
        return dict(UNKNOWN)
    for key in ("total", "pending", "past_due", "failed", "policy_hold"):
        if not _count(value.get(key)):
            return dict(UNKNOWN)
    generated = value.get("generated_at")
    if type(generated) is not int or not 0 < generated <= 10 ** 12:
        return dict(UNKNOWN)
    if value.get("runner") not in RUNNER_STATES:
        return dict(UNKNOWN)
    exact = value.get("policy_hold_exact", False)
    if type(exact) is not bool:
        return dict(UNKNOWN)
    last = value.get("last_execution")
    if last is not None and (type(last) is not int or not 0 < last <= 10 ** 12):
        return dict(UNKNOWN)
    if "captured" in value and value["captured"] != value["generated_at"]:
        return dict(UNKNOWN)
    total, pending, past_due = value["total"], value["pending"], value["past_due"]
    failed, held = value["failed"], value["policy_hold"]
    if (pending > total or failed > total or held > total or past_due > pending):
        return dict(UNKNOWN)
    stamp = _now(now)
    if stamp is None:
        return dict(UNKNOWN)
    age = stamp - value["generated_at"]
    if age < -FUTURE_TOLERANCE_SECONDS:
        return dict(UNKNOWN)
    state = "fresh" if age <= MAX_AGE_SECONDS else "stale"
    alerts = []
    if failed > 0:
        alerts.append({"level": "warning", "code": "action-scheduler-failed", "count": failed})
    if past_due > 0:
        alerts.append({"level": "warning", "code": "action-scheduler-past-due", "count": past_due})
    if held > 0:
        alerts.append({"level": "info", "code": "action-scheduler-policy-hold", "count": held})
    if value["runner"] == "active":
        alerts.append({"level": "warning", "code": "action-scheduler-runner-active"})
    if state == "stale":
        alerts.append({"level": "unknown", "code": "action-scheduler-stale"})
    return {"state": state, "captured": value["generated_at"], "total": total,
            "pending": pending, "past_due": past_due, "failed": failed,
            "runner": value["runner"], "policy_hold": held, "policy_hold_exact": exact,
            "last_execution": last, "alerts": alerts}


def indicators(view):
    """Operator-facing labels; unknown stays unknown even when counts are zero."""
    if type(view) is not dict or view.get("state") == "unknown":
        return {"pending": "Sin verificar", "past_due": "Sin verificar", "failed": "Sin verificar",
                "runner": "Sin verificar", "policy_hold": "Sin verificar",
                "freshness": "No disponible"}
    return {"pending": view["pending"], "past_due": view["past_due"], "failed": view["failed"],
            "runner": {"active": "Activo", "disabled": "Deshabilitado", "unknown": "Sin verificar"}[view["runner"]],
            "policy_hold": (str(view["policy_hold"]) if view.get("policy_hold_exact") is True
                            else "≥" + str(view["policy_hold"])),
            "freshness": "Reciente" if view["state"] == "fresh" else "Vencida"}

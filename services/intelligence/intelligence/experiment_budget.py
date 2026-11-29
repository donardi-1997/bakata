"""Derive nonrevolving experimental budget commitments from validated ledger events."""
from .campaign_economics import MAX_MINOR, report as campaign_report
from .experiment_learning import fields, integer
from .references import ref


def replay_budget(events):
    """Called within the experiment ledger transaction, after domain replay.

    A budget is optional for historical review-only ledgers, but can only be
    established as the first event. No top-ups, automatic expiry or resets.
    """
    policy = None
    reservations = {}
    committed_spend = committed_loss = consumed_spend = consumed_loss = 0
    breaches = []

    def balance():
        return (policy["direct_spend_minor"]-committed_spend-consumed_spend,
                policy["loss_minor"]-committed_loss-consumed_loss)

    for index, event in enumerate(events):
        kind, data = event["kind"], event["data"]
        if kind == "budget-configured":
            if index != 0 or policy is not None:
                raise ValueError("Budget policy must be first and immutable")
            fields(data, ("policy_ref", "direct_spend_minor", "loss_minor", "evidence_required") if "evidence_required" in data else ("policy_ref", "direct_spend_minor", "loss_minor"))
            if "evidence_required" in data and type(data["evidence_required"]) is not bool:
                raise ValueError("Explicit evidence policy boolean required")
            ref(data["policy_ref"])
            for key in ("direct_spend_minor", "loss_minor"):
                integer(data[key], 0, MAX_MINOR)
            policy = data.copy()
        elif policy is None:
            continue
        elif kind in ("registered", "registered-linked"):
            if policy.get("evidence_required",False) and kind != "registered-linked":
                raise ValueError("Linked commercial evidence required")
            if breaches:
                raise ValueError("Budget incident requires review; new reservations frozen")
            b = data["baseline"]
            eid = b["experiment_ref"]
            c = campaign_report(b["campaign"])
            direct = c["scenarios"]["base"]["planned_ad_spend_minor"]+c["plan"]["fixed_test_cost_minor"]
            loss = max(x["worst_case_test_loss_minor"] for x in c["scenarios"].values())
            available_spend, available_loss = balance()
            if direct > available_spend or loss > available_loss:
                raise ValueError("Insufficient experimental budget")
            reservations[eid] = {"state":"reserved","baseline_sha256":data["baseline_sha256"],
                                 "reserved_spend_minor":direct,"reserved_loss_minor":loss,
                                 "consumed_spend_minor":None,"consumed_loss_minor":None,
                                 "released_spend_minor":None,"released_loss_minor":None}
            committed_spend += direct
            committed_loss += loss
        elif kind == "reconciled":
            eid = data["experiment_ref"]
            row = reservations.get(eid)
            if row is None or row["state"] != "reserved" or row["baseline_sha256"] != data["baseline_sha256"]:
                raise ValueError("Missing or mismatched budget reservation")
            a = data["actual"]
            spend = a["ad_spend_minor"]+a["fixed_test_cost_minor"]
            net = (a["retained_revenue_minor"]-a["retained_cost_minor"]-
                   a["failed_delivery_loss_minor"]-a["return_loss_minor"]-spend)
            loss = max(0,-net)
            reserved_spend, reserved_loss = row["reserved_spend_minor"],row["reserved_loss_minor"]
            committed_spend -= reserved_spend
            committed_loss -= reserved_loss
            consumed_spend += spend
            consumed_loss += loss
            row.update(state="settled",consumed_spend_minor=spend,consumed_loss_minor=loss,
                       released_spend_minor=max(0,reserved_spend-spend),
                       released_loss_minor=max(0,reserved_loss-loss))
            # Truthful actuals must survive overruns; never reject or clip them.
            for exceeded, code in (
                (spend>reserved_spend,"reservation-spend-exceeded"),
                (loss>reserved_loss,"reservation-loss-exceeded"),
                (balance()[0]<0,"total-spend-cap-exceeded"),
                (balance()[1]<0,"total-loss-cap-exceeded"),
            ):
                if exceeded:
                    breaches.append({"experiment_ref":eid,"code":code,"revision":event["revision"]})
    if policy is None:
        return {"status":"review-only-unbudgeted","policy":None,"reservations":{},
                "spend_authorized":False,"execution_authorized":False}
    available_spend, available_loss = balance()
    return {"status":"frozen-for-review" if breaches else "budget-review-ready",
            "policy":policy,"reservations":dict(sorted(reservations.items())),
            "reserved_spend_minor":committed_spend,"reserved_loss_minor":committed_loss,
            "consumed_spend_minor":consumed_spend,"consumed_loss_minor":consumed_loss,
            "available_spend_minor":max(0,available_spend),"available_loss_minor":max(0,available_loss),
            "spend_deficit_minor":max(0,-available_spend),"loss_deficit_minor":max(0,-available_loss),
            "breaches":breaches,"spend_authorized":False,"execution_authorized":False}

"""Project reviewed, mature ICO sales into MKT campaign cohorts; no writes."""
from datetime import timedelta, timezone

from .experiment_ledger import ExperimentLedger
from .experiment_sales import digest
from .marketing_attribution import _record, _utc
from .marketing_metrics import report as metrics_report
from .references import ref

VERSION = "marketing-reconciliation-v1"
FIELDS = {"version","archive_ref","ledger_revision","ledger_head_sha256","manifest_sha256",
          "metrics_sha256","sales_sha256","review_ref","coverage_ref","complete","rows"}
ROW_FIELDS = {"order_ref","classification","evidence_ref","campaign_ref","variant_ref",
              "click_utc","placed_utc"}
NONPAID = ("ambiguous","organic","unattributed")
OUTCOME_FIELDS = ("placed_orders","retained_orders","failed_delivery_orders","returned_orders",
                  "retained_revenue_minor","retained_cost_minor","failed_delivery_loss_minor",
                  "return_loss_minor")


def _empty():
    return dict.fromkeys(OUTCOME_FIELDS, 0)


def _add(group, order):
    group["placed_orders"] += 1
    outcome = order["outcome"]
    cost = order["net_cost_minor"]
    if outcome == "retained":
        group["retained_orders"] += 1
        group["retained_revenue_minor"] += order["settled_revenue_minor"]
        group["retained_cost_minor"] += cost
    elif outcome == "returned":
        group["returned_orders"] += 1
        group["return_loss_minor"] += cost
    elif outcome == "failed-delivery-or-cancelled":
        group["failed_delivery_orders"] += 1
        group["failed_delivery_loss_minor"] += cost
    else:
        raise ValueError("Unsupported reconciled outcome")


def report(ledger, metrics_batch, attribution):
    """Read a verified ledger snapshot and project a complete reviewed assignment.

    Operator assertions are not authenticated ad or click records. This function
    neither creates a settlement nor grants permission to spend.
    """
    if not isinstance(ledger, ExperimentLedger):
        raise ValueError("Existing experiment ledger required")
    _record(attribution, FIELDS)
    if attribution["version"] != VERSION or attribution["complete"] is not True:
        raise ValueError("Complete reviewed attribution required")
    for key in ("review_ref","coverage_ref"):
        ref(attribution[key])
    m = metrics_report(metrics_batch)
    s = ledger.snapshot()
    if (type(attribution["ledger_revision"]) is not int or
            attribution["ledger_revision"] != s["revision"] or
            attribution["archive_ref"] != s["archive_ref"] or
            attribution["ledger_head_sha256"] != s["head_sha256"] or
            attribution["manifest_sha256"] != m["manifest_sha256"] or
            attribution["metrics_sha256"] != m["metrics_sha256"]):
        raise ValueError("Stale or mismatched reconciliation scope")

    eid = m["experiment_ref"]
    registrations = [e["data"] for e in s["events"]
                     if e["kind"] in ("registered","registered-linked")
                     and e["data"]["baseline"]["experiment_ref"] == eid]
    settlements = [e for e in s["events"] if e["kind"] == "reconciled-sales"
                   and e["data"]["experiment_ref"] == eid]
    if len(registrations) != 1 or len(settlements) != 1:
        raise ValueError("Mature reviewed Woo settlement required")
    registration = registrations[0]
    baseline = registration["baseline"]
    settlement = settlements[0]
    payload = settlement["data"]
    sales, actual = payload["sales"], payload["actual"]
    if (baseline["product_ref"] != m["product_ref"] or
            baseline["attribution_ref"] != m["manifest_sha256"] or
            payload["baseline_sha256"] != registration["baseline_sha256"] or
            payload["sales_sha256"] != attribution["sales_sha256"] or
            sales["review"]["advertising_ref"] != m["metrics_sha256"] or
            actual["ad_spend_minor"] != m["totals"]["spend_minor"]):
        raise ValueError("Unbound or inconsistent sales evidence")
    start = baseline["starts_on"] + "T00:00:00Z"
    end = baseline["ends_on"] + "T00:00:00Z"
    manifest = metrics_batch["manifest"]
    if ((m["start_utc"],m["end_utc"]) != (start,end) or
            (manifest["start_utc"],manifest["end_utc"]) != (start,end)):
        raise ValueError("Full matching UTC experiment window required")
    # The metrics review must precede or coincide with ledger settlement;
    # the ledger already validates maturity and event chronology.
    from datetime import datetime
    if _utc(m["reviewed_at_utc"]).replace(tzinfo=timezone.utc) > datetime.fromisoformat(settlement["at"]):
        raise ValueError("Metrics review postdates settlement")
    begin, finish = _utc(start), _utc(end)
    lookback = timedelta(days=m["attribution"]["window_days"])
    raw = {r["order_ref"]:r for r in sales["snapshot"]["orders"]}
    reviewed = {r["order_ref"]:r for r in sales["review"]["orders"]}
    rows = attribution["rows"]
    if type(rows) is not list or len(rows) != len(raw) or len(rows) > 40:
        raise ValueError("Complete bounded attribution cohort required")
    groups = {(v["campaign_ref"],v["variant_ref"]):_empty() for v in m["variants"]}
    nonpaid = {name:_empty() for name in NONPAID}
    seen_orders, seen_evidence = set(), set()
    for row in rows:
        _record(row, ROW_FIELDS)
        key, evidence = row["order_ref"], ref(row["evidence_ref"])
        if (type(key) is not str or key not in raw or key in seen_orders or
                evidence in seen_evidence):
            raise ValueError("Unknown or duplicate order/evidence")
        seen_orders.add(key)
        seen_evidence.add(evidence)
        classification = row["classification"]
        if classification == "paid":
            pair = (ref(row["campaign_ref"]), ref(row["variant_ref"]))
            if pair not in groups:
                raise ValueError("Unknown paid variant")
            clicked, placed = _utc(row["click_utc"]), _utc(row["placed_utc"])
            if (not begin <= clicked <= placed < finish or placed-clicked > lookback or
                    placed.date().isoformat() != raw[key]["placed_on"]):
                raise ValueError("Inconsistent reviewed click/order time")
            group = groups[pair]
        elif type(classification) is str and classification in NONPAID:
            if any(row[k] is not None for k in ("campaign_ref","variant_ref","click_utc","placed_utc")):
                raise ValueError("Uncertain/nonpaid order must not claim a campaign")
            group = nonpaid[classification]
        else:
            raise ValueError("Explicit attribution classification required")
        _add(group, reviewed[key])
    if seen_orders != set(raw):
        raise ValueError("Incomplete assignments")
    combined = list(groups.values()) + list(nonpaid.values())
    if any(sum(g[k] for g in combined) != actual[k] for k in OUTCOME_FIELDS):
        raise ValueError("Attribution does not reconcile with settled outcomes")

    paid = [dict(campaign_ref=v["campaign_ref"], variant_ref=v["variant_ref"],
                 outcomes=groups[(v["campaign_ref"],v["variant_ref"])],
                 ad_spend_minor=v["metrics"]["spend_minor"])
            for v in m["variants"]]
    totals = {k:actual[k] for k in OUTCOME_FIELDS}
    totals.update(ad_spend_minor=actual["ad_spend_minor"],
                  fixed_test_cost_minor=actual["fixed_test_cost_minor"])
    totals["contribution_minor"] = totals["retained_revenue_minor"] - sum(
        totals[k] for k in ("retained_cost_minor","failed_delivery_loss_minor",
                            "return_loss_minor","ad_spend_minor","fixed_test_cost_minor"))
    canonical = dict(attribution, rows=sorted(rows,key=lambda r:r["order_ref"]))
    return dict(version=VERSION, archive_ref=s["archive_ref"], ledger_revision=s["revision"],
                ledger_head_sha256=s["head_sha256"], product_ref=m["product_ref"],
                experiment_ref=eid, platform=m["platform"], currency="COP",
                manifest_sha256=m["manifest_sha256"], metrics_sha256=m["metrics_sha256"],
                sales_sha256=payload["sales_sha256"], attribution_sha256=digest(canonical),
                start_utc=start,end_utc=end,review_ref=attribution["review_ref"],
                coverage_ref=attribution["coverage_ref"], coverage="reviewed-complete",
                paid_variants=paid, nonpaid=nonpaid, totals=totals,
                unallocated_fixed_test_cost_minor=actual["fixed_test_cost_minor"],
                source_authenticated=False,causality_verified=False,spend_authorized=False,
                execution_authorized=False,woo_mutation=False,ledger_mutation=False)

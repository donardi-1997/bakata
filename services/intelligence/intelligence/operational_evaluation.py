"""Daily, offline, read-only commercial evaluation from a verified ledger snapshot."""
from datetime import timedelta

from .commercial_action import Policy, classify
from .demand_trends import report as demand_report
from .experiment_learning import day, fields, integer, report as learning_report
from .experiment_ledger import canonical, digest
from .references import ref

MAX_PRODUCTS = 20
MAX_CONFIG_BYTES = 524288


def evaluate(ledger, config):
    """A single consistent ledger snapshot; never trust caller-supplied learning or balances."""
    return evaluate_snapshot(ledger.snapshot(),config)


def evaluate_snapshot(s, config, *, require_all=True):
    """Trusted internal snapshot; scoped use only by lifecycle review."""
    if len(canonical(config).encode("ascii")) > MAX_CONFIG_BYTES:
        raise ValueError("Evaluation configuration exceeds capacity")
    fields(config, ("schedule_ref","policy_ref","interval_days","first_due","products"))
    ref(config["schedule_ref"])
    ref(config["policy_ref"])
    integer(config["interval_days"],1,30)
    first=day(config["first_due"])
    now=day(s["as_of"])
    if now<first:
        return None
    slot=first+timedelta(days=((now-first).days//config["interval_days"])*config["interval_days"])
    products=config["products"]
    if not isinstance(products,list) or not 1<=len(products)<=MAX_PRODUCTS:
        raise ValueError("Expected 1–20 reviewed product configurations")
    inputs={}
    for row in products:
        fields(row,("product_ref","policy","operations","demand","next_plan"))
        product=ref(row["product_ref"])
        if product in inputs:
            raise ValueError("Duplicate configured product")
        # Financial limits come exclusively from the shared ledger. No caller override.
        fields(row["policy"],set(Policy.__dataclass_fields__)-{"available_direct_spend_minor","available_loss_minor"})
        inputs[product]=row
    histories={}
    outcomes={}
    linked={}
    for event in s["events"]:
        data=event["data"]
        if event["kind"] in ("registered","registered-linked"):
            b=data["baseline"]
            eid=b["experiment_ref"]
            histories[eid]={"baseline":b,"baseline_sha256":data["baseline_sha256"],"actual":None}
            linked[eid]=event["kind"]=="registered-linked"
        elif event["kind"] in ("reconciled","reconciled-sales"):
            eid=data["experiment_ref"]
            histories[eid]["actual"]=data["actual"]
            outcomes[eid]=event["kind"]
    missing=sorted({x["baseline"]["product_ref"] for x in histories.values()}-set(inputs))
    if missing and require_all:
        raise ValueError("Configuration omits registered products")
    budget=s["budget"]
    available_spend=budget.get("available_spend_minor",0)
    available_loss=budget.get("available_loss_minor",0)
    results=[]
    for product,row in sorted(inputs.items()):
        policy={**row["policy"],"available_direct_spend_minor":available_spend,"available_loss_minor":available_loss}
        Policy(**policy)
        history=[h for _,h in sorted(histories.items()) if h["baseline"]["product_ref"]==product]
        learning=None
        pending=[]
        if history:
            learning={"currency":"COP","as_of":s["as_of"],"policy_ref":config["policy_ref"],
                      "maturity_days":s["maturity_days"],"min_completed":policy["min_completed"],"experiments":history}
            checked=learning_report(learning)
            pending=[{"experiment_ref":h["experiment_ref"],"status":h["status"],"mature_on":h["mature_on"]}
                     for h in checked["experiments"] if h["actual"] is None]
        demand=row["demand"]
        demand_stale=False
        if demand is not None:
            # Revalidate evidence at the date on which it was reviewed, then
            # recompute at current date. Never refresh a stale measurement by fiat.
            reviewed=demand_report(demand)
            if reviewed["product_ref"]!=product or day(reviewed["as_of"])>now:
                raise ValueError("Demand identity or review date invalid")
            latest=now-timedelta(days=now.weekday())
            lag=min(reviewed["policy"]["max_lag_weeks"],policy["max_demand_lag_weeks"])
            if day(reviewed["window_end"])<latest-timedelta(weeks=lag):
                demand=None
                demand_stale=True
            else:
                demand={**demand,"as_of":s["as_of"]}
        result=classify({"currency":"COP","product_ref":product,"as_of":s["as_of"],
                         "policy_ref":config["policy_ref"],"policy":policy,"operations":row["operations"],
                         "learning":learning,"demand":demand,"next_plan":row["next_plan"]})
        blockers=[]
        if budget["status"]=="frozen-for-review":
            blockers.append("ledger-budget-frozen")
        if budget["status"]=="review-only-unbudgeted":
            blockers.append("ledger-budget-not-configured")
        gaps=[]
        if any(not linked[h["baseline"]["experiment_ref"]] for h in history):
            gaps.append("historical-baseline-unlinked")
        if any(h["actual"] is not None and outcomes[h["baseline"]["experiment_ref"]]!="reconciled-sales" for h in history):
            gaps.append("historical-outcome-manual")
        if demand_stale:
            gaps.append("demand-window-expired")
        if any(h["status"]=="missing-outcome" for h in pending):
            gaps.append("mature-outcomes-missing")
        action=result["recommendation"]
        if blockers:
            action="suspend"
        elif gaps and action in ("scale","discard"):
            action="hold"
        results.append({"product_ref":product,"recommendation":action,
                        "analytical_recommendation":result["recommendation"],
                        "reasons":sorted(set(blockers+gaps+result["reasons"])),
                        "risk_flags":sorted(set(blockers+result["risk_flags"])),
                        "evidence_gaps":sorted(set(gaps+result["evidence_gaps"])),
                        "performance_flags":result["performance_flags"],"observed":result["observed"],
                        "next_plan":result["next_plan"],"demand_status":result["demand_status"],
                        "pending_experiments":pending,"evidence_refs":result["evidence_refs"]})
    return {"schema":"bakata-operational-evaluation-v1","schedule_ref":config["schedule_ref"],
            "policy_ref":config["policy_ref"],"config_sha256":digest(canonical(config)),
            "archive_ref":s["archive_ref"],"ledger_revision":s["revision"],"ledger_head_sha256":s["head_sha256"],
            "slot":slot.isoformat(),"as_of":s["as_of"],"next_due":(slot+timedelta(days=config["interval_days"])).isoformat(),
            "budget_status":budget["status"],"available_spend_minor":available_spend,"available_loss_minor":available_loss,
            "rows":results,"human_review_required":True,"evidence_authenticated":False,
            "spend_authorized":False,"execution_authorized":False,"woo_mutation":False}

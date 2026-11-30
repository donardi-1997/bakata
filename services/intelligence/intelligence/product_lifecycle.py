"""ICO-06: reviewed product lifecycle in the same experiment ledger.

States describe administrative review, never physical launch or publication.
"""
from datetime import datetime
from .campaign_economics import report as campaign_report
from .experiment_learning import fields, day
from .experiment_evidence import require_sha
from .experiment_budget import replay_budget
from .references import ref

REVIEW_ACTIONS = {"approve-test","optimize","approve-scale-review","discard","hold"}
MANUAL_ACTIONS = {"suspend","resume"}
REVIEW_STATES = {"discovered","review-pending","optimizing","test-review-ready","scale-review-ready"}


def hash_value(value):
    from .experiment_ledger import canonical, digest
    return digest(canonical(value))


def product_evaluation(snapshot, config, product):
    from .operational_evaluation import evaluate_snapshot
    if not isinstance(config,dict) or not isinstance(config.get("products"),list) or len(config["products"])!=1:
        raise ValueError("One reviewed product configuration required")
    if config["products"][0]["product_ref"]!=product:
        raise ValueError("Lifecycle evaluation product mismatch")
    result=evaluate_snapshot(snapshot,config,require_all=False)
    if result is None or len(result["rows"])!=1:
        raise ValueError("Current evaluation required")
    return result


def transition(state, action, pending, evaluation, config):
    if state=="discarded":
        raise ValueError("Discarded product is terminal")
    if action=="suspend":
        if state=="suspended":
            raise ValueError("Already suspended")
        return "suspended",None
    if action=="resume":
        if state!="suspended" or pending:
            raise ValueError("Resume requires suspended product without pending experiments")
        return "review-pending",None
    if state not in REVIEW_STATES or pending:
        raise ValueError("Complete pending experiments or resume before review")
    row=evaluation["rows"][0]
    recommendation=row["recommendation"]
    if action=="discard":
        if recommendation!="discard" or row["evidence_gaps"] or row["risk_flags"]:
            raise ValueError("Discard requires current corroborated loss recommendation")
        return "discarded",None
    if action=="hold":
        if recommendation!="hold":
            raise ValueError("Hold requires matching evaluation")
        return "review-pending",None
    if action=="optimize":
        if recommendation!="optimize" or row["risk_flags"] or row["evidence_gaps"]:
            raise ValueError("Optimize requires current recommendation")
        return "optimizing",None
    if action not in ("approve-test","approve-scale-review"):
        raise ValueError("Unsupported lifecycle action")
    if evaluation["budget_status"]!="budget-review-ready" or row["risk_flags"]:
        raise ValueError("Current budget and risk review required")
    # Initial experiments can build history; all other evidence gaps must be closed.
    if set(row["evidence_gaps"])-{"insufficient-current-reconciled-history","historical-baseline-unlinked","historical-outcome-manual"}:
        raise ValueError("Current operational, demand and plan evidence required")
    if row["demand_status"] not in ("corroborated-rising","corroborated-stable"):
        raise ValueError("Corroborated nonadverse demand required")
    proposal=config["products"][0]["next_plan"]
    if proposal is None or campaign_report(proposal["campaign"])["status"]!="scenario-review-ready":
        raise ValueError("Review-ready prospective campaign required")
    if action=="approve-scale-review":
        if recommendation!="scale" or row["evidence_gaps"]:
            raise ValueError("Scale requires current eligible recommendation and linked history")
        target="scale-review-ready"
    else:
        if recommendation not in ("hold","optimize"):
            raise ValueError("Test approval cannot bypass scale, suspension or discard")
        target="test-review-ready"
    return target,hash_value(proposal["campaign"])


def replay_lifecycle(events, archive_ref, maturity, as_of):
    products={}
    history={}
    decision_refs=set()
    for i,event in enumerate(events):
        kind,d=event["kind"],event["data"]
        now=datetime.fromisoformat(event["at"]).date()
        rev=event["revision"]
        if kind=="lifecycle-enrolled":
            fields(d,("product_ref","decision_ref","discovery_ref"))
            product=ref(d["product_ref"])
            if product in products:
                raise ValueError("Product already enrolled")
            for key in ("decision_ref","discovery_ref"):
                ref(d[key])
            if d["decision_ref"] in decision_refs:
                raise ValueError("Duplicate lifecycle decision")
            decision_refs.add(d["decision_ref"])
            past=[e for e,h in history.items() if h["product_ref"]==product]
            pending=sorted(e for e in past if not history[e]["settled"])
            state="testing" if pending else "review-pending" if past else "discovered"
            products[product]={"state":state,"discovery_ref":d["discovery_ref"],
                               "decision_ref":d["decision_ref"],"reviewer_ref":event["actor_ref"],
                               "state_revision":rev,"state_on":now.isoformat(),"pending":pending,
                               "approval":None,"evaluation_sha256":None,"enrolled_with_history":bool(past)}
        elif kind=="lifecycle-transition":
            fields(d,("product_ref","decision_ref","reason_ref","action","config","evaluation_sha256"))
            product=ref(d["product_ref"])
            for key in ("decision_ref","reason_ref"):
                ref(d[key])
            if d["decision_ref"] in decision_refs or product not in products:
                raise ValueError("Missing product or duplicate lifecycle decision")
            decision_refs.add(d["decision_ref"])
            p=products[product]
            action=d["action"]
            evaluation=None
            if action in REVIEW_ACTIONS:
                require_sha(d["evaluation_sha256"])
                snap={"archive_ref":archive_ref,"maturity_days":maturity,"revision":rev-1,
                      "head_sha256":event["previous_sha256"],"as_of":now.isoformat(),
                      "events":events[:i],"budget":replay_budget(events[:i])}
                evaluation=product_evaluation(snap,d["config"],product)
                if hash_value(evaluation)!=d["evaluation_sha256"]:
                    raise ValueError("Lifecycle evaluation changed since review")
            elif action in MANUAL_ACTIONS:
                if d["config"] is not None or d["evaluation_sha256"] is not None:
                    raise ValueError("Manual safety transition takes no evaluation")
            else:
                raise ValueError("Unsupported lifecycle action")
            target,plan=transition(p["state"],action,p["pending"],evaluation,d["config"])
            p.update(state=target,decision_ref=d["decision_ref"],reviewer_ref=event["actor_ref"],
                     state_revision=rev,state_on=now.isoformat(),evaluation_sha256=d["evaluation_sha256"],
                     approval=None if plan is None else {"campaign_sha256":plan,"revision":rev,"approved_on":now.isoformat()})
        elif kind in ("registered","registered-linked"):
            b=d["baseline"]
            product=b["product_ref"]
            eid=b["experiment_ref"]
            if product in products:
                p=products[product]
                approval=p["approval"]
                if (p["state"] not in ("test-review-ready","scale-review-ready") or p["pending"] or approval is None
                    or approval["revision"]!=rev-1 or approval["approved_on"]!=now.isoformat()
                    or approval["campaign_sha256"]!=hash_value(b["campaign"]) or kind!="registered-linked"):
                    raise ValueError("Enrolled product requires fresh matching linked test approval")
                p.update(state="testing",pending=[eid],approval=None,state_revision=rev,state_on=now.isoformat())
            history[eid]={"product_ref":product,"settled":False}
        elif kind in ("reconciled","reconciled-sales"):
            eid=d["experiment_ref"]
            h=history[eid]
            h["settled"]=True
            p=products.get(h["product_ref"])
            if p is not None:
                p["pending"].remove(eid)
                if not p["pending"] and p["state"]=="testing":
                    p.update(state="review-pending",state_revision=rev,state_on=now.isoformat())
    revision=len(events)
    for p in products.values():
        a=p["approval"]
        p["approval_current"]=bool(a and a["revision"]==revision and a["approved_on"]==as_of.date().isoformat())
        p["human_review_required"]=True
        p["spend_authorized"]=False
        p["execution_authorized"]=False
        p["woo_mutation"]=False
    return dict(sorted(products.items()))

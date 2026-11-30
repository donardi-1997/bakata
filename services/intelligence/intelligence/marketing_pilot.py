"""MKT-07 offline launch-readiness rehearsal; never executes provider actions."""
from datetime import timedelta, timezone

from .campaign_economics import MAX_MINOR, report as campaign_report
from .experiment_ledger import ExperimentLedger, utc
from .experiment_learning import integer
from .experiment_sales import digest
from .marketing_attribution import report as manifest_report, _record, _utc
from .references import ref

VERSION="marketing-pilot-v1"
FIELDS={"version","mode","pilot_ref","archive_ref","ledger_revision","ledger_head_sha256",
        "reviewed_at_utc","review_ref","account_ref","account_cap_minor","controls","selections"}
CONTROLS={"privacy","payment","fulfillment","account-cap","manual-stop","access","monitoring"}
ITEM={"manifest","manifest_sha256","experiment_ref","provider_cap_minor",
      "creative_review_ref","operations_review_ref"}


def report(ledger,config):
    """Evaluate explicit reviewed assertions and existing ICO reservations.

    The result is not a launch token. Provider controls are unverified; all live
    execution is disabled. No external calls, persistence or ledger mutation.
    """
    if not isinstance(ledger,ExperimentLedger):
        raise ValueError("Existing experiment ledger required")
    _record(config,FIELDS)
    if config["version"]!=VERSION or config["mode"]!="offline-rehearsal":
        raise ValueError("Only offline pilot rehearsal supported")
    for k in ("pilot_ref","archive_ref","review_ref","account_ref"):
        ref(config[k])
    integer(config["ledger_revision"],1,2000)
    from .experiment_sales import sha
    sha(config["ledger_head_sha256"])
    integer(config["account_cap_minor"],1,MAX_MINOR)
    _record(config["controls"],CONTROLS)
    for value in config["controls"].values():
        ref(value)
    reviewed=_utc(config["reviewed_at_utc"]).replace(tzinfo=timezone.utc)
    selections=config["selections"]
    if type(selections) is not list or not 1<=len(selections)<=5:
        raise ValueError("One to five products required")
    ids,products,prepared=set(),set(),[]
    for item in selections:
        _record(item,ITEM)
        eid=ref(item["experiment_ref"])
        for k in ("creative_review_ref","operations_review_ref"):
            ref(item[k])
        integer(item["provider_cap_minor"],1,MAX_MINOR)
        m=manifest_report(item["manifest"])
        manifest=m["manifest"]
        product=manifest["product_ref"]
        if (m["manifest_sha256"]!=item["manifest_sha256"] or
                manifest["experiment_ref"]!=eid or manifest["platform"]!="meta" or
                eid in ids or product in products):
            raise ValueError("Duplicate or inconsistent Meta pilot selection")
        ids.add(eid)
        products.add(product)
        prepared.append((eid,product,item,manifest))
    now=utc(ledger.clock())
    s=ledger.snapshot()
    blockers=[]
    if (config["archive_ref"],config["ledger_revision"],config["ledger_head_sha256"])!=(
            s["archive_ref"],s["revision"],s["head_sha256"]):
        blockers.append("stale-or-mismatched-ledger")
    if not timedelta(0)<=now-reviewed<=timedelta(minutes=15) or reviewed.date()!=now.date():
        blockers.append("pilot-review-not-current")
    b=s["budget"]
    policy=b.get("policy") or {}
    if b["status"]!="budget-review-ready":
        blockers.append("budget-not-review-ready")
    if not policy.get("evidence_required",False) or not policy.get("sales_required",False):
        blockers.append("mandatory-linked-evidence-and-sales-policy-required")
    registered={e["data"]["baseline"]["experiment_ref"]:e for e in s["events"]
                if e["kind"] in ("registered","registered-linked")}
    # One pilot scope: no hidden competing pending experiment in this archive.
    pending={eid for eid,v in b["reservations"].items() if v["state"]=="reserved"}
    if pending!=ids:
        blockers.append("pilot-does-not-cover-all-open-reservations")
    rows=[]
    totals=dict(reserved_spend_minor=0,reserved_loss_minor=0,provider_cap_minor=0)
    for eid,product,item,m in sorted(prepared,key=lambda x:x[0]):
        issues=[]
        event=registered.get(eid)
        reservation=b["reservations"].get(eid)
        life=s["lifecycle"].get(product)
        cap=item["provider_cap_minor"]
        totals["provider_cap_minor"]+=cap
        spend=loss=planned=None
        if not life or life["state"]!="testing" or life["pending"]!=[eid]:
            issues.append("product-not-in-matching-testing-state")
        if event is None or event["kind"]!="registered-linked":
            issues.append("missing-linked-registration")
        else:
            d=event["data"]
            baseline=d["baseline"]
            if (baseline["product_ref"]!=product or baseline["attribution_ref"]!=item["manifest_sha256"]
                    or m["start_utc"]!=baseline["starts_on"]+"T00:00:00Z"
                    or m["end_utc"]!=baseline["ends_on"]+"T00:00:00Z"):
                issues.append("registration-manifest-mismatch")
            campaign=campaign_report(baseline["campaign"])
            planned=campaign["scenarios"]["base"]["planned_ad_spend_minor"]
            if campaign["status"]!="scenario-review-ready":
                issues.append("frozen-campaign-not-review-ready")
            if cap>planned:
                issues.append("provider-cap-exceeds-frozen-ad-plan")
            if (reservation is None or reservation["state"]!="reserved" or
                    reservation["baseline_sha256"]!=d["baseline_sha256"]):
                issues.append("missing-matching-open-reservation")
            else:
                spend=reservation["reserved_spend_minor"]
                loss=reservation["reserved_loss_minor"]
                totals["reserved_spend_minor"]+=spend
                totals["reserved_loss_minor"]+=loss
                expected_loss=max(x["worst_case_test_loss_minor"] for x in campaign["scenarios"].values())
                if spend!=planned+campaign["plan"]["fixed_test_cost_minor"] or loss!=expected_loss:
                    issues.append("reservation-plan-mismatch")
        start=_utc(m["start_utc"]).replace(tzinfo=timezone.utc)
        end=_utc(m["end_utc"]).replace(tzinfo=timezone.utc)
        if not start<=now<end:
            issues.append("outside-experiment-window")
        rows.append(dict(experiment_ref=eid,product_ref=product,
            manifest_sha256=item["manifest_sha256"],start_utc=m["start_utc"],end_utc=m["end_utc"],
            reserved_spend_minor=spend,reserved_loss_minor=loss,planned_ad_spend_minor=planned,
            provider_cap_minor=cap,blockers=issues))
    if config["account_cap_minor"]!=totals["provider_cap_minor"]:
        blockers.append("account-cap-must-match-selected-provider-caps")
    ready=not blockers and all(not row["blockers"] for row in rows)
    return dict(version=VERSION,mode="offline-rehearsal",pilot_ref=config["pilot_ref"],
        archive_ref=s["archive_ref"],ledger_revision=s["revision"],ledger_head_sha256=s["head_sha256"],
        reviewed_at_utc=config["reviewed_at_utc"],config_sha256=digest(config),
        status="offline-review-ready" if ready else "blocked",rows=rows,totals=totals,
        blockers=blockers,live_status="no-go",human_review_required=True,
        provider_controls_verified=False,source_authenticated=False,launch_authorized=False,
        spend_authorized=False,execution_authorized=False,ledger_mutation=False,woo_mutation=False)

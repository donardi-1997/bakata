"""ICO-07: minimized historical operational view, no actions or external access."""
import argparse
from contextlib import closing
from datetime import timedelta
import json
import os
from pathlib import Path

from .experiment_ledger import ExperimentLedger, canonical, digest
from .experiment_learning import day
from .operational_evaluation import evaluate_snapshot, MAX_CONFIG_BYTES
from .operational_scheduler import unique_object

MAX_BYTES=262144
MONEY=("reserved_spend_minor","reserved_loss_minor","consumed_spend_minor","consumed_loss_minor",
       "available_spend_minor","available_loss_minor","spend_deficit_minor","loss_deficit_minor")


def amount(v):
    return None if v is None else str(v)


def export(ledger,config):
    s=ledger.snapshot()
    e=evaluate_snapshot(s,config)
    if e is None:
        raise ValueError("Evaluation not due")
    rows={r["product_ref"]:r for r in e["rows"]}
    if set(s["lifecycle"])-set(rows):
        raise ValueError("Configuration omits enrolled products")
    b=s["budget"]
    policy=b["policy"]
    budget={"status":b["status"],"policy_ref":policy["policy_ref"] if policy else None,
            "direct_cap_minor":amount(policy["direct_spend_minor"]) if policy else None,
            "loss_cap_minor":amount(policy["loss_minor"]) if policy else None,
            **{k:amount(b.get(k)) for k in MONEY},
            "breach_count":len(b.get("breaches",[]))}
    experiments={}
    for event in s["events"]:
        d=event["data"]
        if event["kind"] in ("registered","registered-linked"):
            baseline=d["baseline"]
            eid=baseline["experiment_ref"]
            experiments[eid]={"experiment_ref":eid,"product_ref":baseline["product_ref"],
                "starts_on":baseline["starts_on"],"ends_on":baseline["ends_on"],
                "mature_on":(day(baseline["ends_on"])+timedelta(days=s["maturity_days"])).isoformat(),
                "linked":event["kind"]=="registered-linked","outcome":"pending",
                "net_minor":None,"baseline_sha256":d["baseline_sha256"]}
        elif event["kind"] in ("reconciled","reconciled-sales"):
            actual=d["actual"]
            net=actual["retained_revenue_minor"]-sum(actual[k] for k in (
                "retained_cost_minor","failed_delivery_loss_minor","return_loss_minor","ad_spend_minor","fixed_test_cost_minor"))
            experiments[d["experiment_ref"]].update(outcome="reviewed-sales" if event["kind"]=="reconciled-sales" else "manual",
                                                    net_minor=amount(net))
    output=[]
    for product,r in sorted(rows.items()):
        life=s["lifecycle"].get(product)
        exp=[v for _,v in sorted(experiments.items()) if v["product_ref"]==product]
        if len(exp)>100:
            raise ValueError("Too many experiments for review")
        for x in exp:
            reservation=b["reservations"].get(x["experiment_ref"])
            x["reservation"]=None if reservation is None else {
                k:amount(reservation[k]) for k in ("reserved_spend_minor","reserved_loss_minor",
                                                   "consumed_spend_minor","consumed_loss_minor")}
        obs=r["observed"]
        plan=r["next_plan"]
        state=life["state"] if life else "not-enrolled"
        output.append({"product_ref":product,"state":state,
            "decision_ref":life["decision_ref"] if life else None,
            "state_on":life["state_on"] if life else None,
            "state_revision":life["state_revision"] if life else None,
            "approval_current":life["approval_current"] if life else False,
            "recommendation":r["recommendation"],
            "flags":sorted(set(r["risk_flags"]+r["evidence_gaps"]+r["performance_flags"]+r["reasons"])),
            "demand":r["demand_status"],"submitted":obs["submitted_experiments"],"completed":obs["completed_experiments"],
            "orders":obs["placed_orders"],"retained":obs["retained_orders"],
            "net_minor":amount(obs["net_minor"]),"gross_loss_minor":amount(obs["gross_realized_loss_minor"]),
            "plan_orders":plan["placed_orders"],"plan_spend_minor":amount(plan["direct_spend_minor"]),
            "plan_loss_minor":amount(plan["worst_case_loss_minor"]),"experiments":exp})
    result={"schema":"bakata-operational-center-v1","mode":"offline-review","currency":"COP","archive_ref":s["archive_ref"],
            "as_of":s["as_of"],"revision":s["revision"],"head_sha256":s["head_sha256"],
            "config_sha256":e["config_sha256"],"evaluation_sha256":digest(canonical(e)),
            "policy_ref":e["policy_ref"],"budget":budget,"rows":output,
            "evidence_authenticated":False,"spend_authorized":False,"execution_authorized":False,"woo_mutation":False}
    encode(result)
    return result


def encode(result):
    raw=canonical(result)
    if len(raw.encode("ascii"))>MAX_BYTES:
        raise ValueError("Operational view exceeds 256 KiB; no partial export")
    return raw


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ledger",required=True,type=Path)
    p.add_argument("--archive-ref",required=True)
    p.add_argument("--config",required=True,type=Path)
    args=p.parse_args()
    os.umask(0o077)
    try:
        with args.config.open("rb") as f:
            raw=f.read(MAX_CONFIG_BYTES+1)
        if not 0<len(raw)<=MAX_CONFIG_BYTES:
            raise ValueError("Invalid config size")
        config=json.loads(raw.decode("utf-8"),object_pairs_hook=unique_object)
        with closing(ExperimentLedger(args.ledger,archive_ref=args.archive_ref)) as ledger:
            result=encode(export(ledger,config))
        print(result)
    except Exception:
        p.exit(1,"Operational export blocked; review private input and ledger integrity.\n")


if __name__=="__main__":
    main()

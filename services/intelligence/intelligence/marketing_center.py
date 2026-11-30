"""MKT-05 minimized aggregate projection from verified local evidence."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path

from .experiment_ledger import ExperimentLedger, canonical
from .experiment_sales import digest
from .marketing_attribution import _object, _constant, _record
from .marketing_evaluation import report as evaluate
from .marketing_metrics import report as metrics_report
from .marketing_reconciliation import OUTCOME_FIELDS

MAX_BYTES=262144
MAX_CONFIG_BYTES=2097152
AUTHORITY=("source_authenticated","causality_verified","winner_declared",
           "spend_authorized","execution_authorized","woo_mutation","ledger_mutation")


def export(ledger, metrics_batch, attribution, policy):
    result=evaluate(ledger,metrics_batch,attribution,policy)
    traffic=metrics_report(metrics_batch)
    if traffic["metrics_sha256"]!=result["metrics_sha256"]:
        raise ValueError("Metrics changed during projection")
    by_variant={(v["campaign_ref"],v["variant_ref"]):v["metrics"] for v in traffic["variants"]}
    rows=[]
    for v in result["variants"]:
        m=v["metrics"]
        t=by_variant[(v["campaign_ref"],v["variant_ref"])]
        rows.append(dict(campaign_ref=v["campaign_ref"],variant_ref=v["variant_ref"],
                         **{k:m[k] for k in OUTCOME_FIELDS},
                         ad_spend_minor=m["ad_spend_minor"],
                         impressions=t["impressions"],link_clicks=t["link_clicks"],
                         reported_conversions=t["reported_conversions"],
                         recommendation=v["recommendation"],reasons=v["reasons"]))
    totals={k:result["experiment"][k] for k in OUTCOME_FIELDS+(
        "ad_spend_minor","fixed_test_cost_minor","contribution_minor")}
    totals.update({k:traffic["totals"][k] for k in ("impressions","link_clicks","reported_conversions")})
    out=dict(schema="bakata-marketing-center-v1",mode="offline-review",currency="COP",
             **{k:result[k] for k in ("archive_ref","ledger_revision","ledger_head_sha256",
                  "as_of","product_ref","experiment_ref","platform","start_utc","end_utc",
                  "manifest_sha256","metrics_sha256","sales_sha256","attribution_sha256",
                  "baseline_sha256","policy_sha256")},
             evaluation_sha256=digest(result),policy_ref=result["policy"]["policy_ref"],
             mature_on=result["experiment"]["mature_on"],
             recommendation=result["experiment"]["recommendation"],
             reasons=sorted(set(result["experiment"]["reasons"]+result["experiment"]["evidence_gaps"])),
             variants=rows,nonpaid=[dict(classification=k,**v) for k,v in sorted(result["nonpaid"].items())],
             totals=totals,**{k:False for k in AUTHORITY})
    encode(out)
    return out


def encode(result):
    raw=canonical(result)
    if len(raw.encode("ascii"))>MAX_BYTES:
        raise ValueError("Marketing projection too large")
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
            raise ValueError("Config size")
        c=json.loads(raw.decode("utf-8"),object_pairs_hook=_object,parse_constant=_constant)
        _record(c,{"metrics_batch","attribution","policy"})
        with closing(ExperimentLedger(args.ledger,archive_ref=args.archive_ref)) as ledger:
            output=encode(export(ledger,**c))
        print(output)
    except Exception:
        p.exit(1,"Marketing projection blocked; inspect private inputs and ledger.\n")


if __name__=="__main__":
    main()

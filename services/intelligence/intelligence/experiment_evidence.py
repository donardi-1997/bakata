"""Freeze reviewed Dropify/catalog profitability evidence for prospective experiments."""
from datetime import datetime, timezone, time
import re

from .campaign_economics import BPS, MAX_MINOR, report as campaign_report
from .decisions import dossier_digest
from .experiment_learning import day, fields, integer
from .linked_review import get_dossier, timestamp
from .references import ref

MONEY_KEYS = ("sale_price_minor","supplier_cost_minor","shipping_minor","fixed_fee_minor",
              "return_reserve_minor","other_cost_minor","variable_deduction_bps")


def require_sha(value):
    if not isinstance(value,str) or not re.fullmatch(r"[0-9a-f]{64}",value):
        raise ValueError("Explicit SHA-256 required")
    return value


def product_ref(store, external_id):
    if not isinstance(store,str) or not re.fullmatch(r"[1-9][0-9]{0,9}",store):
        raise ValueError("Invalid Dropify store")
    if not isinstance(external_id,str) or not re.fullmatch(r"[1-9][0-9]{0,29}",external_id):
        raise ValueError("Invalid Dropify product")
    return ref("dropify."+store+"."+external_id)


def preview(bridge, commercial, link_id, *, now):
    """Recompute from actual archive connections. No URLs, titles or raw rows exported."""
    d = get_dossier(bridge,commercial,link_id,now=now)
    c,l,e = d["catalog"],d["link"],d["evaluation"]
    ob = e["commercial_observation"]
    return {"version":"experiment-evidence-v1","dossier_sha256":dossier_digest(d),
            "reviewed_at":d["as_of"],"valid_until":d["valid_until"],
            "store_id":c["store_id"],"external_id":c["external_id"],"captured_at":c["captured_at"],
            "link_ref":l["id"],"mapping_ref":l["mapping_ref"],"cost_ref":l["cost_ref"],
            "evaluation_ref":e["id"],"evaluation_sha256":e["sha256"],"evaluation_at":e["as_of"],
            "rubric":e["rubric"],"commercial_observation":ob,
            "economics":e["economics"],"criterion_refs":[{"criterion":x["criterion"],"evidence_ref":x["evidence_ref"]}
                                                         for x in e["components"]]}


def validate(evidence, baseline, at):
    """Replay verifies the frozen contract, not present-day availability or authenticity."""
    fields(evidence, ("version","dossier_sha256","reviewed_at","valid_until","store_id","external_id",
                      "captured_at","link_ref","mapping_ref","cost_ref","evaluation_ref","evaluation_sha256",
                      "evaluation_at","rubric","commercial_observation","economics","criterion_refs",
                      "failed_delivery_assumption_ref","return_assumption_ref"))
    if evidence["version"] != "experiment-evidence-v1":
        raise ValueError("Unsupported evidence version")
    for k in ("dossier_sha256","evaluation_sha256"):
        require_sha(evidence[k])
    for k in ("link_ref","mapping_ref","cost_ref","evaluation_ref","rubric",
              "failed_delivery_assumption_ref","return_assumption_ref"):
        ref(evidence[k])
    if baseline["product_ref"] != product_ref(evidence["store_id"],evidence["external_id"]):
        raise ValueError("Evidence product mismatch")
    reviewed,expiry,captured,evaluated = (timestamp(evidence[k]) for k in
                                        ("reviewed_at","valid_until","captured_at","evaluation_at"))
    if reviewed != at or not captured <= reviewed <= expiry or not evaluated <= reviewed:
        raise ValueError("Invalid evidence chronology")
    # At least the declared UTC start boundary must be covered by the review.
    if datetime.combine(day(baseline["starts_on"]),time.min,tzinfo=timezone.utc) > expiry:
        raise ValueError("Evidence expires before planned start")
    ob = evidence["commercial_observation"]
    fields(ob,("source","external_id","observed_at"))
    ref(ob["source"])
    ref(ob["external_id"])
    if timestamp(ob["observed_at"]) > evaluated:
        raise ValueError("Observation postdates evaluation")
    components = evidence["criterion_refs"]
    expected = {"profitability","demand","supplier_reliability","logistics","advertising","differentiation","return_risk"}
    if not isinstance(components,list) or len(components)!=len(expected):
        raise ValueError("Incomplete criterion evidence")
    keys=set()
    for item in components:
        fields(item,("criterion","evidence_ref"))
        ref(item["evidence_ref"])
        ref(item["criterion"])
        keys.add(item["criterion"])
        if item["criterion"]=="profitability" and item["evidence_ref"]!=evidence["cost_ref"]:
            raise ValueError("Cost reference mismatch")
    if keys!=expected:
        raise ValueError("Incomplete or duplicate criterion evidence")
    economics=evidence["economics"]
    fields(economics,MONEY_KEYS)
    for k in MONEY_KEYS:
        integer(economics[k],1 if k=="sale_price_minor" else 0,
                BPS if k=="variable_deduction_bps" else MAX_MINOR)
    c=campaign_report(baseline["campaign"])["costs"]
    sale=economics["sale_price_minor"]
    retained=sum(economics[k] for k in ("supplier_cost_minor","shipping_minor","fixed_fee_minor","other_cost_minor"))
    retained+=(sale*economics["variable_deduction_bps"]+BPS-1)//BPS
    # The scoring reserve is NOT a retained-order cost: IC-01 models failures
    # and returns as separate exclusive outcomes with separately reviewed assumptions.
    if c["sale_price_minor"]!=sale or c["retained_cost_minor"]!=retained:
        raise ValueError("Campaign price or retained cost differs from reviewed economics")

"""Reviewed WooCommerce order snapshots to IC-05 aggregates. No live calls."""
from datetime import datetime
import hashlib
import json
import re

from .experiment_learning import fields, integer, day, MAX_TOTAL
from .campaign_economics import MAX_MINOR
from .linked_review import timestamp
from .references import ref

MAX_ROWS = 40
SCHEMA = "bakata-sales-orders-v1"


def sha(value):
    if not isinstance(value,str) or not re.fullmatch(r"[0-9a-f]{64}",value):
        raise ValueError("Expected opaque SHA-256 reference")
    return value


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True,
                                    allow_nan=False).encode("ascii")).hexdigest()


def aggregate(batch, baseline, at):
    fields(batch, ("snapshot","review"))
    s,r=batch["snapshot"],batch["review"]
    fields(s, ("schema","currency","store_ref","token_namespace","product_ref","woo_product_id",
               "mapping_ref","attribution_ref","starts_on","ends_on","captured_at","orders"))
    if s["schema"]!=SCHEMA or s["currency"]!="COP":
        raise ValueError("Unsupported sales snapshot")
    for key in ("store_ref","mapping_ref","product_ref","attribution_ref"):
        ref(s[key])
    sha(s["token_namespace"])
    if not isinstance(s["woo_product_id"],str) or not re.fullmatch(r"[1-9][0-9]{0,18}",s["woo_product_id"]):
        raise ValueError("Invalid Woo product ID")
    for key in ("product_ref","attribution_ref","starts_on","ends_on"):
        if s[key]!=baseline[key]:
            raise ValueError("Sales snapshot does not match frozen baseline")
    start,end=day(s["starts_on"]),day(s["ends_on"])
    captured=timestamp(s["captured_at"])
    if not end<=captured.date() or captured>at:
        raise ValueError("Sales snapshot must follow experiment and not be future")
    fields(r, ("snapshot_sha256","evidence_ref","coverage_ref","advertising_ref","fixed_cost_ref",
               "complete","ad_spend_minor","fixed_test_cost_minor","orders"))
    if r["complete"] is not True or sha(r["snapshot_sha256"])!=digest(s):
        raise ValueError("Complete matching reviewed snapshot required")
    for k in ("evidence_ref","coverage_ref","advertising_ref","fixed_cost_ref"):
        ref(r[k])
    for k in ("ad_spend_minor","fixed_test_cost_minor"):
        integer(r[k],0,MAX_TOTAL)
    if not isinstance(s["orders"],list) or not isinstance(r["orders"],list) or len(s["orders"])!=len(r["orders"]) or len(s["orders"])>MAX_ROWS:
        raise ValueError("Complete bounded order cohort required")
    orders={}
    for row in s["orders"]:
        fields(row,("order_ref","placed_on","status","paid_date_present","total_minor","refund_minor"))
        key=sha(row["order_ref"])
        if key in orders or not start<=day(row["placed_on"])<end:
            raise ValueError("Duplicate or out-of-window order")
        if row["status"] not in ("completed","refunded","failed","cancelled") or type(row["paid_date_present"]) is not bool:
            raise ValueError("Unsupported or nonterminal Woo order")
        integer(row["total_minor"],1,MAX_MINOR)
        integer(row["refund_minor"],0,row["total_minor"])
        orders[key]=row
    actual={"evidence_ref":r["evidence_ref"],"recorded_on":at.date().isoformat(),"reconciled":True,
            "placed_orders":len(orders),"retained_orders":0,"failed_delivery_orders":0,"returned_orders":0,
            "retained_revenue_minor":0,"retained_cost_minor":0,"failed_delivery_loss_minor":0,
            "return_loss_minor":0,"ad_spend_minor":r["ad_spend_minor"],"fixed_test_cost_minor":r["fixed_test_cost_minor"]}
    review_refs=set()
    for row in r["orders"]:
        fields(row,("order_ref","outcome","settlement_ref","fulfillment_ref","settled_revenue_minor","net_cost_minor"))
        key=sha(row["order_ref"])
        order=orders.pop(key,None)
        if order is None:
            raise ValueError("Missing, duplicate or unrelated reviewed order")
        for k in ("settlement_ref","fulfillment_ref"):
            ref(row[k])
        if row["settlement_ref"] in review_refs:
            raise ValueError("Duplicate order settlement reference")
        review_refs.add(row["settlement_ref"])
        revenue,cost=row["settled_revenue_minor"],row["net_cost_minor"]
        integer(revenue,0,MAX_MINOR)
        integer(cost,0,MAX_MINOR)
        status,paid,total,refund=(order[k] for k in ("status","paid_date_present","total_minor","refund_minor"))
        outcome=row["outcome"]
        if outcome=="retained":
            if status!="completed" or not paid or refund!=0 or revenue!=total:
                raise ValueError("Retained order requires full reviewed settlement without refund")
            actual["retained_orders"]+=1
            actual["retained_revenue_minor"]+=revenue
            actual["retained_cost_minor"]+=cost
        elif outcome=="returned":
            if status!="refunded" or not paid or refund!=total or revenue!=0:
                raise ValueError("Return requires reviewed full refund and no residual revenue")
            actual["returned_orders"]+=1
            actual["return_loss_minor"]+=cost
        elif outcome=="failed-delivery-or-cancelled":
            if status not in ("failed","cancelled") or revenue!=0 or (paid and refund!=total) or (not paid and refund!=0):
                raise ValueError("Failed/cancelled order requires no retained revenue")
            actual["failed_delivery_orders"]+=1
            actual["failed_delivery_loss_minor"]+=cost
        else:
            raise ValueError("Explicit supported terminal outcome required")
    if orders:
        raise ValueError("Missing reviewed orders")
    return actual


def validate_sales_history(events):
    namespace=None
    seen=set()
    settlement_refs=set()
    product_to_woo,woo_to_product={},{}
    policy={}
    for e in events:
        kind,data=e["kind"],e["data"]
        if kind=="budget-configured":
            policy=data
        elif kind=="reconciled" and policy.get("sales_required",False):
            raise ValueError("Reviewed Woo sales reconciliation required")
        elif kind=="reconciled-sales":
            s,r=data["sales"]["snapshot"],data["sales"]["review"]
            scope=(s["store_ref"],s["token_namespace"])
            if namespace is not None and namespace!=scope:
                raise ValueError("Sales scope or token namespace changed")
            namespace=scope
            product,woo=s["product_ref"],s["woo_product_id"]
            if product_to_woo.setdefault(product,woo)!=woo or woo_to_product.setdefault(woo,product)!=product:
                raise ValueError("Conflicting reviewed Woo product mapping")
            for row in s["orders"]:
                key=row["order_ref"]
                if key in seen:
                    raise ValueError("Order already reconciled in ledger")
                seen.add(key)
            for row in r["orders"]:
                key=row["settlement_ref"]
                if key in settlement_refs:
                    raise ValueError("Settlement already reconciled in ledger")
                settlement_refs.add(key)
    return {"status":"reviewed-snapshots" if namespace else "no-sales-snapshots",
            "store_ref":namespace[0] if namespace else None,
            "token_namespace":namespace[1] if namespace else None,
            "unique_order_count":len(seen),"source_authenticated":False}

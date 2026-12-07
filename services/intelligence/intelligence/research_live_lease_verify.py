"""Exact nftables verification for the one-shot kernel lease (nft JSON v1).

No rule creation or provider traffic. Unknown expressions, extra objects or
unbounded elements fail closed. The returned remaining seconds are a
point-in-time kernel observation, not permission to renew.
"""
from .research_live_kernel_lease import KernelLease, MAX_LEASE_SECONDS
from .research_live_stop import EmergencyStop


def inspect_lease(lease,raw,*,active,max_remaining=MAX_LEASE_SECONDS):
    if (type(lease) is not KernelLease or type(active) is not bool
            or type(max_remaining) is not int or not 0<=max_remaining<=MAX_LEASE_SECONDS):
        raise ValueError("Exact lease verification scope required")
    b=lease.binding
    common={"family":"inet","table":lease.table}
    rows=EmergencyStop._objects(raw)
    expected=[{"table":{"family":"inet","name":lease.table}},
              {"set":{**common,"name":"lease","type":"ipv4_addr","flags":["timeout"]}}]
    for hook in ("forward","input","output"):
        expected.append({"chain":{**common,"name":"guard_"+hook,"type":"filter","hook":hook,
                                  "prio":-10,"policy":"accept"}})
    def match(left,right,op="=="):
        return {"match":{"op":op,"left":left,"right":right}}
    def interface(key,value):
        return match({"meta":{"key":key}},value)
    def field(protocol,key,value):
        return match({"payload":{"protocol":protocol,"field":key}},value)
    def rule(chain,expr):
        expected.append({"rule":{**common,"chain":"guard_"+chain,"expr":expr}})
    rule("forward",[interface("iifname",b.bridge),interface("oifname",b.uplink),
                    field("ip","saddr",b.proxy),field("ip","daddr","@lease"),
                    field("tcp","dport",443),match({"ct":{"key":"state"}},{"set":["established","new"]}),
                    {"accept":None}])
    rule("forward",[interface("iifname",b.uplink),interface("oifname",b.bridge),
                    field("ip","saddr","@lease"),field("ip","daddr",b.proxy),
                    field("tcp","sport",443),match({"ct":{"key":"state"}},"established","in"),
                    {"accept":None}])
    for chain,key in (("forward","iifname"),("forward","oifname"),("input","iifname"),("output","oifname")):
        rule(chain,[interface(key,b.bridge),{"drop":None}])
    if len(rows)!=len(expected) or set(rows[1])!={"set"}:
        raise ValueError("Unexpected lease objects")
    elements=rows[1]["set"].pop("elem",[])
    if rows!=expected or not isinstance(elements,list):
        raise ValueError("Kernel lease rules drifted")
    if not active:
        if elements:
            raise ValueError("Lease not empty")
        return 0
    if len(elements)!=1 or set(elements[0])!={"elem"}:
        raise ValueError("Expected exactly one timed destination")
    elem=elements[0]["elem"]
    if (not isinstance(elem,dict) or set(elem)!={"val","timeout","expires"}
            or elem["val"]!=b.provider or type(elem["timeout"]) is not int
            or type(elem["expires"]) is not int
            or not 0<elem["expires"]<=min(elem["timeout"],max_remaining)
            or not 0<elem["timeout"]<=MAX_LEASE_SECONDS):
        raise ValueError("Kernel deadline unverified")
    return elem["expires"]

"""Deny-only startup of the exact guarded proxy, after isolated DB boot.

No reservation, grant, secret access or supplier call. Caller holds the
lifecycle lock and owns teardown. This is a rehearsal, not live approval.
"""
import ipaddress
import json
import os
import time

from .research_live_shape import ShapeDocker
from .research_live_shape_boot import PrivateDnsGuard
from .research_live_proxy_gate import publish_gate
from .research_live_recovery import load_binding
from .research_live_resources import COMPACT_LAB, require_capacity
from .research_live_launcher import preflight
from .research_live_pilot import PilotLedger


def verify_proxy_routes(rows,plan):
    expected={plan.private_subnet:None,plan.boundary.subnet:None,
              "default":str(ipaddress.IPv4Network(plan.boundary.subnet).network_address+1)}
    if not isinstance(rows,list) or len(rows)!=3:
        raise ValueError("Unexpected proxy routes")
    actual={}
    devices={}
    for row in rows:
        dst=row.get("dst")
        if (dst not in expected or dst in actual or row.get("gateway")!=expected[dst]
                or not isinstance(row.get("dev"),str)
                or (dst!="default" and row.get("scope")!="link")):
            raise ValueError("Unexpected proxy route")
        actual[dst]=row.get("gateway")
        devices[dst]=row["dev"]
    if (actual!=expected or devices["default"]!=devices[plan.boundary.subnet]
            or devices[plan.private_subnet]==devices[plan.boundary.subnet]):
        raise ValueError("Unexpected proxy route device")


class ProxyDnsGuard(PrivateDnsGuard):
    def routes(self):
        verify_proxy_routes(json.loads(self.call("/usr/sbin/ip","-j","-4","route","show")),self.plan)
        rows=json.loads(self.call("/usr/sbin/ip","-j","-6","route","show"))
        if not isinstance(rows,list) or any(r.get("dst")=="default" for r in rows):
            raise ValueError("Unexpected IPv6 default route")

    def listeners(self):
        rows=self.call("/usr/bin/ss","-H","-ltn").splitlines()
        return [r.split()[3] for r in rows if len(r.split())>=5 and r.split()[3].endswith(":8443")]


PROBE = """import socket,ssl,sys
from pathlib import Path
p=Path(sys.argv[1]); ip=sys.argv[2]
ctx=ssl.create_default_context(cafile=str(p/'ca.pem'))
ctx.load_cert_chain(str(p/'client.pem'),str(p/'client.key'))
with ctx.wrap_socket(socket.create_connection((ip,8443),timeout=2),server_hostname='proxy.research.invalid') as s:
    s.settimeout(2)
    s.sendall(b'CONNECT api.dropi.co:443 HTTP/1.1\\r\\nHost: api.dropi.co:443\\r\\n\\r\\n')
    if s.recv(1)!=b'':raise ValueError('Unexpected admission')
print('MTLS_NO_RESERVATION_DENIED')
"""


def boot_guarded_proxy(state,binding,docker,deny,ledger,*,clock=time.time,sleep=time.sleep):
    if (os.geteuid()!=0 or type(docker) is not ShapeDocker or not docker.plan.guarded_proxy
            or type(ledger) is not PilotLedger or ledger.path!=binding.root/"ledger.sqlite"
            or load_binding(state)!=binding or deny.binding!=docker.plan.boundary
            or binding.run!=docker.plan.run or binding.until!=docker.plan.until
            or ledger.status()["state"]!="ready"):
        raise ValueError("Exact deny-only guarded startup required")
    plan=docker.plan
    def check():
        deny.verify()
        if clock()>=binding.until or ledger.status()["state"]!="ready":
            raise ValueError("Rehearsal deadline or reservation changed")
        preflight(binding,profile=COMPACT_LAB)
        obj=docker.verify("container",binding.proxy,"proxy",running=True)
        db=docker.inspect("container",binding.database)
        nets=obj["NetworkSettings"]["Networks"]
        expected={binding.private_network:plan.proxy_private,binding.egress_network:plan.boundary.proxy}
        if len(nets)!=2 or {v["NetworkID"]:v["IPAddress"] for v in nets.values()}!=expected:
            raise ValueError("Unexpected proxy addresses")
        return obj["State"]["Pid"],db["State"]["Pid"]
    deny.verify()
    docker.verify("container",binding.proxy,"proxy")
    require_capacity(COMPACT_LAB,active=("database",))
    if clock()>=binding.until-30:
        raise ValueError("Insufficient guarded startup time")
    docker.call(["container","start",binding.proxy],timeout=10)
    pp,dp=check()
    proxy=ProxyDnsGuard(pp,plan)
    try:
        database=PrivateDnsGuard(dp,plan)
        try:
            if proxy.listeners():
                raise ValueError("Listener open before gate")
            proxy.install()
            def admitted():
                if check()!=(pp,dp):raise ValueError("Namespace owner changed")
                database.verify()
                proxy.verify()
                if proxy.listeners():raise ValueError("Listener opened before release")
                return True
            publish_gate(binding,verify_runtime=admitted,clock=clock)
            end=min(binding.until,clock()+8)
            while clock()<end:
                observed=proxy.listeners()
                if observed==[plan.proxy_private+":8443"]:break
                if observed:raise ValueError("Unexpected listener address")
                sleep(.2)
            else:raise ValueError("Guarded proxy listener absent")
            if check()!=(pp,dp):raise ValueError("Namespace owner changed")
            database.verify();proxy.verify()
            if database.call("/usr/bin/python3","-I","-c",PROBE,str(binding.client_pki),plan.proxy_private).strip()!="MTLS_NO_RESERVATION_DENIED":
                raise ValueError("mTLS denial evidence absent")
            if check()!=(pp,dp):raise ValueError("Namespace owner changed")
            database.verify();proxy.verify()
            return {"proxy":"guarded-running","mtls":"verified","reservation":"denied",
                    "dns":"blocked-both-namespaces","provider_calls":0}
        finally:database.close()
    finally:proxy.close()

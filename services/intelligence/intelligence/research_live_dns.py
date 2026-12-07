"""Pure DNS containment contract for the isolated live reader.

Docker embedded DNS can forward via the daemon. Block it inside the exact
pilot network namespaces BEFORE live code or credentials are admitted.
Static host entries preserve hostname/TLS verification; no runtime DNS.
No subprocess, privileged namespace entry or live activation here.
"""
from dataclasses import dataclass
import ipaddress

from .research_egress import AUTHORITY, HOST, approved_destination


@dataclass(frozen=True)
class DnsBoundary:
    proxy_private: str
    provider: str

    def __post_init__(self):
        if not isinstance(self.proxy_private,str) or not isinstance(self.provider,str):
            raise ValueError("Canonical IPv4 required")
        ip=ipaddress.IPv4Address(self.proxy_private)
        if str(ip)!=self.proxy_private or ip not in ipaddress.IPv4Network("10.0.0.0/8"):
            raise ValueError("Exact private proxy IPv4 required")
        if approved_destination("CONNECT",AUTHORITY,[self.provider])!=(self.provider,):
            raise ValueError("Exact public provider IPv4 required")

    def host_args(self):
        return ("--add-host", "proxy.research.invalid:"+self.proxy_private,
                "--add-host", HOST+":"+self.provider)

    def rules(self):
        # raw OUTPUT is before Docker's nat OUTPUT port translation.
        common=(("-p","udp","-m","udp","--dport","53","-j","DROP"),
                ("-p","tcp","-m","tcp","--dport","53","-j","DROP"))
        return {"ipv4":(("-d","127.0.0.11/32","-j","DROP"),)+common,
                "ipv6":common}

    def verify_prefixes(self,observed):
        for family,rules in self.rules().items():
            actual=observed.get(family)
            if not isinstance(actual,(list,tuple)) or tuple(tuple(r) for r in actual[:len(rules)])!=rules:
                raise ValueError("Namespace DNS guard unverified")
        return True

"""Pure, bounded host firewall contract for a future live-reader provisioner.

No subprocess, firewall mutation or live activation. Rules are inserted ahead
of broad Docker accepts and removed only after confirmed scoped teardown.
The trusted deployment must verify actual kernel rules, route and DNS behavior.
"""
from dataclasses import dataclass
import ipaddress
import re

from .research_egress import AUTHORITY, approved_destination


@dataclass(frozen=True)
class EgressBinding:
    bridge: str
    uplink: str
    subnet: str
    proxy: str
    provider: str
    run: str

    def __post_init__(self):
        if (not isinstance(self.run,str) or not re.fullmatch(r"pilot-[0-9a-f]{16}",self.run)
                or self.bridge!="bk-e"+self.run[-8:]
                or not isinstance(self.uplink,str) or not re.fullmatch(r"(?:ens|enp|eth)[A-Za-z0-9]{1,12}",self.uplink)
                or self.bridge==self.uplink):
            raise ValueError("Exact reviewed bridge and uplink required")
        if not all(isinstance(v,str) for v in (self.subnet,self.proxy,self.provider)):
            raise ValueError("Canonical IPv4 strings required")
        net=ipaddress.IPv4Network(self.subnet,strict=True)
        ip=ipaddress.IPv4Address(self.proxy)
        if (str(net)!=self.subnet or str(ip)!=self.proxy or net.prefixlen!=24
                or not net.subnet_of(ipaddress.IPv4Network("10.0.0.0/8"))
                or ip not in net or ip in (net.network_address,net.broadcast_address,net.network_address+1)):
            raise ValueError("Dedicated private proxy address required")
        if approved_destination("CONNECT",AUTHORITY,[self.provider])!=(self.provider,):
            raise ValueError("Canonical public provider IPv4 required")

    @property
    def tag(self):
        return "bakata-egress-"+self.run

    def rules(self,*,allow_provider=False):
        """Return exact top-of-chain rule prefixes for both address families.

        Deny-only is the default. Caller must establish these rules BEFORE
        creating the external bridge. No DNS, host access or IPv6 exceptions.
        Return traffic is restricted to an established provider TCP connection.
        """
        if type(allow_provider) is not bool:
            raise ValueError("Explicit allow decision required")
        b,u=self.bridge,self.uplink
        comment=("-m","comment","--comment",self.tag)
        def tagged(match,target):
            return tuple(match)+comment+("-j",target)
        outgoing=("-i",b)
        incoming=("-o",b)
        denied=(tagged(outgoing,"DROP"),tagged(incoming,"DROP"))
        host=(tagged(outgoing,"DROP"),)
        rules=denied
        if allow_provider:
            established=("-m","conntrack","--ctstate","ESTABLISHED")
            rules=(
                tagged(("-s",self.proxy+"/32","-d",self.provider+"/32","-i",b,"-o",u,
                                "-p","tcp","-m","tcp","--dport","443",
                                "-m","conntrack","--ctstate","NEW,ESTABLISHED"),"ACCEPT"),
                tagged(("-s",self.provider+"/32","-d",self.proxy+"/32","-i",u,"-o",b,
                                "-p","tcp","-m","tcp","--sport","443")+established,"ACCEPT"),
            )+denied
        return {"ipv4":{"INPUT":host,"DOCKER-USER":rules},
                "ipv6":{"INPUT":host,"DOCKER-USER":denied}}

    def verify_prefixes(self,observed,*,allow_provider=False):
        """Compare normalized rule token sequences at the enforcement point.

        A missing, reordered or additional preceding rule blocks admission.
        The caller must separately prove FORWARD reaches DOCKER-USER first,
        that all rules use the intended kernel backend, and no bypass exists.
        """
        expected=self.rules(allow_provider=allow_provider)
        for family,chains in expected.items():
            for chain,rules in chains.items():
                actual=observed.get(family,{}).get(chain)
                if not isinstance(actual,(tuple,list)) or tuple(tuple(r) for r in actual[:len(rules)])!=rules:
                    raise ValueError("Scoped firewall prefix unverified")
        return True


    def transition_payload(self,observed,*,allow_provider):
        """Build one atomic IPv4 filter transaction, never execute it.

        Opening requires the exact closed prefix; closing requires the exact
        open prefix. Both require unique owned rules and unchanged IPv6/INPUT.
        Caller must independently verify backend, topology, route, DNS, live
        authorization, recovery/watchdog and quiescence before opening.
        On uncertain state, cut egress independently and reconcile; do not retry.
        """
        if type(allow_provider) is not bool:
            raise ValueError("Explicit transition required")
        prior=self.rules(allow_provider=not allow_provider)
        self.verify_prefixes(observed,allow_provider=not allow_provider)
        for family,chains in prior.items():
            for chain,rules in chains.items():
                actual=observed[family][chain]
                if tuple(tuple(r) for r in actual if self.tag in r)!=rules:
                    raise ValueError("Duplicate or unexpected scoped rule")
        accepts=self.rules(allow_provider=True)["ipv4"]["DOCKER-USER"][:2]
        if allow_provider:
            commands=["-I DOCKER-USER 1 "+" ".join(r) for r in reversed(accepts)]
        else:
            commands=["-D DOCKER-USER "+" ".join(r) for r in accepts]
        return ("*filter\n"+"\n".join(commands)+"\nCOMMIT\n").encode("ascii")

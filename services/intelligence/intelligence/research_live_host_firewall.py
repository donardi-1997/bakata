"""Internal deny-only host firewall adapter for a disposable pilot bridge.

No live allow operation, no CLI, no credential access. The trusted caller
holds the lifecycle lock and records durable intent BEFORE invoking this
adapter. Failures leave any inserted deny rules in place for reconciliation.
"""
import json
import os
import shlex
import subprocess

from .research_live_egress import EgressBinding

BINARIES={"ipv4":"/usr/sbin/iptables","ipv6":"/usr/sbin/ip6tables"}
ENV={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C"}
MAX_OUTPUT=1024*1024


def command(args):
    proc=subprocess.run(args,env=ENV,stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                        timeout=5,check=False)
    if proc.returncode or len(proc.stdout)>MAX_OUTPUT:
        raise RuntimeError("Host firewall observation or mutation uncertain")
    return proc.stdout.decode("utf-8")


class DenyAdapter:
    def __init__(self,binding,execute=command):
        if type(binding) is not EgressBinding or os.geteuid()!=0:
            raise ValueError("Trusted scoped firewall controller required")
        self.binding=binding
        self.execute=execute

    def _run(self,family,*args):
        return self.execute([BINARIES[family],"-w","2","-t","filter",*args])

    def _rules(self,family,chain):
        rows=[]
        for line in self._run(family,"-S",chain).splitlines():
            tokens=tuple(shlex.split(line))
            if tokens[:2]==("-A",chain):
                rows.append(tokens[2:])
            elif tokens not in (("-N",chain),("-P",chain,"ACCEPT"),("-P",chain,"DROP")):
                raise ValueError("Unrecognized firewall listing")
        return tuple(rows)

    def _backend_and_order(self):
        for family,binary in BINARIES.items():
            version=self.execute([binary,"--version"]).strip()
            if "(nf_tables)" not in version:
                raise ValueError("Unreviewed firewall backend")
            forward=self._rules(family,"FORWARD")
            if not forward or forward[0]!=("-j","DOCKER-USER"):
                raise ValueError("Docker forwarding order unverified")

    def _bridge_absent(self):
        links=json.loads(self.execute(["/usr/sbin/ip","-j","link","show"]))
        if (not isinstance(links,list) or not links
                or any(not isinstance(x,dict) or not isinstance(x.get("ifname"),str) for x in links)
                or self.binding.bridge in {x["ifname"] for x in links}):
            raise ValueError("Bridge absence unverified")

    def _owned(self,family,chain):
        return tuple(r for r in self._rules(family,chain) if self.binding.tag in r)

    def verify(self):
        self._backend_and_order()
        expected=self.binding.rules()
        observed={family:{chain:self._rules(family,chain) for chain in chains}
                  for family,chains in expected.items()}
        self.binding.verify_prefixes(observed)
        for family,chains in expected.items():
            for chain,rules in chains.items():
                if tuple(r for r in observed[family][chain] if self.binding.tag in r)!=rules:
                    raise ValueError("Duplicate or drifted scoped rule")
        return True

    def install(self):
        """Install both-family drops before any external bridge exists.

        Never retry a partially applied operation automatically. An ambiguous
        mutation leaves the durable intent and existing deny rules intact.
        """
        self._backend_and_order()
        self._bridge_absent()
        expected=self.binding.rules()
        for family,chains in expected.items():
            for chain in chains:
                if self._owned(family,chain):
                    raise ValueError("Existing scoped rules require reconciliation")
        for family,chains in expected.items():
            for chain,rules in chains.items():
                for rule in reversed(rules):
                    self._bridge_absent()
                    self._run(family,"-I",chain,"1",*rule)
        self.verify()
        self._bridge_absent()

    def remove_after_teardown(self):
        """Remove only exact deny rules after creator quiescence and teardown.

        Caller must independently establish that no late Docker create can
        occur and retain the durable intent if any verification fails.
        """
        self._bridge_absent()
        expected=self.binding.rules()
        # Validate all owned rules before deleting any; partial deny-only
        # installation can be reconciled, but never delete unknown rules.
        for family,chains in expected.items():
            for chain,rules in chains.items():
                owned=self._owned(family,chain)
                if len(set(owned))!=len(owned) or any(r not in rules for r in owned):
                    raise ValueError("Unexpected scoped firewall rules")
        for family,chains in expected.items():
            for chain,rules in chains.items():
                for rule in self._owned(family,chain):
                    self._bridge_absent()
                    self._run(family,"-D",chain,*rule)
        self._bridge_absent()
        if any(self._owned(family,chain) for family,chains in expected.items() for chain in chains):
            raise RuntimeError("Scoped firewall cleanup uncertain")

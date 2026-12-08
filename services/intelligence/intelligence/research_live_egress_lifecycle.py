"""Internal egress lifecycle adapter; no CLI or provider credentials.

The trusted provisioner must own the lifecycle lock and verify immutable
runtime, route, topology, DNS, independent stop hook and one-shot approval.
This adapter is not itself the authority to run the pilot.
"""
import os
from pathlib import Path
import subprocess
import time

from .research_live_egress import EgressBinding
from .research_live_grant import consume_grant
from .research_live_host_firewall import DenyAdapter
from .research_live_kernel_lease import KernelLease, MAX_LEASE_SECONDS
from .research_live_lease_verify import inspect_lease
from .research_live_stop import EmergencyStop, command, load_intent, persist_intent

# Reserve time for a bounded nft transaction and verification; actual
# expiration is checked independently after commit.
COMMAND_RESERVE=15


def restore(payload):
    p=subprocess.run(["/usr/sbin/iptables-restore","--wait","2","--noflush"],
                     input=payload,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                     timeout=5,check=False,
                     env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C"})
    if p.returncode:
        raise RuntimeError("Scoped filter transition uncertain")


class EgressLifecycle:
    def __init__(self,state,root,binding,*,until,clock=time.time,monotonic=time.monotonic,
                 execute=command,firewall=None,apply_filter=restore,intent_state=None):
        if (os.geteuid()!=0 or type(binding) is not EgressBinding or type(until) is not int
                or not isinstance(state,Path) or not isinstance(root,Path)
                or not state.is_absolute() or root!=state/"runs"/binding.run):
            raise ValueError("Trusted exact lifecycle scope required")
        if intent_state is not None and intent_state != state/"egress":
            raise ValueError("Exact separate egress intent directory required")
        self.state,self.root,self.binding,self.until=state if intent_state is None else intent_state,root,binding,until
        self.clock,self.monotonic=clock,monotonic
        self.execute,self.apply_filter=execute,apply_filter
        self.firewall=DenyAdapter(binding) if firewall is None else firewall
        if type(self.firewall) is not DenyAdapter or self.firewall.binding!=binding:
            raise ValueError("Exact firewall adapter required")
        self.lease=KernelLease(binding)
        self.stop=EmergencyStop(binding,execute)
        self._limit=None
        self._attempted=False

    def _listing(self):
        return self.execute(["-j","list","table","inet",self.lease.table])

    def _observed(self):
        self.firewall._backend_and_order()
        return {family:{chain:self.firewall._rules(family,chain) for chain in chains}
                for family,chains in self.binding.rules().items()}

    def _no_stop(self):
        rows=EmergencyStop._objects(self.execute(["-j","list","tables"]))
        if any(set(r)!={"table"} for r in rows):
            raise ValueError("Unverified table inventory")
        if any(r["table"].get("family")=="inet" and r["table"].get("name")==self.stop.table for r in rows):
            raise ValueError("Stopped run cannot reopen")

    def _current(self):
        if load_intent(self.state)!=self.binding:
            raise ValueError("Durable intent mismatch")
        self._no_stop()

    def prepare(self):
        """Call under lifecycle lock before creating an external bridge."""
        self._no_stop()
        persist_intent(self.state,self.binding)
        try:
            self.firewall.install()
            self.execute(["-f","-"],self.lease.install_payload())
            inspect_lease(self.lease,self._listing(),active=False)
            self.firewall.verify()
        except BaseException:
            self.stop.close()
            raise

    def grant(self,*,verify_runtime):
        """Consume exactly one claim after the trusted runtime checks.

        Both filters must agree. The timed set stays empty until the final
        transaction. Any error triggers independent permanent closure.
        """
        if self._attempted:
            raise ValueError("Grant already attempted")
        self._attempted=True
        self._current()
        try:
            if verify_runtime() is not True:
                raise ValueError("Runtime admission unverified")
            self.firewall.verify()
            inspect_lease(self.lease,self._listing(),active=False)
            self._current()
            now=self.clock()
            remaining=self.until-now
            if not COMMAND_RESERVE+1<remaining<=MAX_LEASE_SECONDS:
                raise ValueError("Insufficient bounded grant window")
            self._limit=self.monotonic()+remaining
            # Compute payload after the durable checks. Use a shorter lease
            # than the pilot deadline to budget bounded command latency.
            payload=consume_grant(self.root,self.lease,until=self.until-COMMAND_RESERVE,clock=self.clock)
            ordinary=self.binding.transition_payload(self._observed(),allow_provider=True)
            self.apply_filter(ordinary)
            self._current()
            self.execute(["-f","-"],payload)
            self.observe()
        except BaseException:
            self.close()
            raise

    def observe(self):
        self._current()
        if self._limit is None:
            raise ValueError("Lease not granted")
        remaining=int(min(self.until-self.clock(),self._limit-self.monotonic()))
        if not 0<remaining<=MAX_LEASE_SECONDS:
            raise ValueError("Lifecycle deadline reached")
        expires=inspect_lease(self.lease,self._listing(),active=True,max_remaining=remaining)
        self.binding.transition_payload(self._observed(),allow_provider=False)
        return expires

    def close(self):
        """Cut traffic before Docker cleanup; keep the stop table indefinitely.

        Ordinary rule and set reconciliation are separate cleanup steps.
        Do not remove guards while a late creator may still exist.
        """
        if load_intent(self.state)!=self.binding:
            raise ValueError("Durable intent mismatch")
        return self.stop.close()

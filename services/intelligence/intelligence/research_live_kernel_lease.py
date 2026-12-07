"""Pure kernel-expiring egress guard for a dedicated pilot bridge.

An independent nftables base chain runs before the regular filter chain.
Its accept verdict cannot override later drops; its drop is terminal.
The existing iptables deny rules remain the primary gate. A timed set is
empty initially; the kernel closes the exact exception on expiry even if
the controller is dead. No execution, renewal, or live approval here.
"""
from .research_live_egress import EgressBinding

MAX_LEASE_SECONDS=300


class KernelLease:
    def __init__(self,binding):
        if type(binding) is not EgressBinding:
            raise ValueError("Exact egress binding required")
        self.binding=binding
        self.table="bk_guard_"+binding.run[-16:]

    def install_payload(self):
        b=self.binding
        return f'''create table inet {self.table}
add set inet {self.table} lease {{ type ipv4_addr; flags timeout; }}
add chain inet {self.table} guard_forward {{ type filter hook forward priority -10; policy accept; }}
add chain inet {self.table} guard_input {{ type filter hook input priority -10; policy accept; }}
add chain inet {self.table} guard_output {{ type filter hook output priority -10; policy accept; }}
add rule inet {self.table} guard_forward iifname "{b.bridge}" oifname "{b.uplink}" ip saddr {b.proxy} ip daddr @lease tcp dport 443 ct state {{ new, established }} accept
add rule inet {self.table} guard_forward iifname "{b.uplink}" oifname "{b.bridge}" ip saddr @lease ip daddr {b.proxy} tcp sport 443 ct state established accept
add rule inet {self.table} guard_forward iifname "{b.bridge}" drop
add rule inet {self.table} guard_forward oifname "{b.bridge}" drop
add rule inet {self.table} guard_input iifname "{b.bridge}" drop
add rule inet {self.table} guard_output oifname "{b.bridge}" drop
'''.encode("ascii")

    def grant_payload(self,*,now,until):
        """One short grant; the trusted caller must durably prevent re-grants.

        Caller supplies a fresh current clock and must bound command latency.
        The kernel timeout begins when the transaction commits, not at now.
        """
        if type(now) is not int or type(until) is not int or not 0<until-now<=MAX_LEASE_SECONDS:
            raise ValueError("Bounded kernel lease required")
        return f"add element inet {self.table} lease {{ {self.binding.provider} timeout {until-now}s }}\n".encode("ascii")

    def revoke_payload(self):
        """Empty only the dedicated set, preserving all deny rules."""
        return f"flush set inet {self.table} lease\n".encode("ascii")

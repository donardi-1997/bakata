# Independent emergency stop — candidate, 2026-12-07

The cleanup-only recovery module persists a root-only, exclusive fsynced
egress intent before any future live bridge creation. It creates a dedicated
inet nftables table with unconditional scoped forward, input and output
drops at priority -20. The exact JSON structure is checked against the
expected table, chains and rules; unknown or drifted state is not success.
Repeated recovery verifies and retains the same table. There is no grant,
secret read, table deletion or live activation path in this module.
The permanent per-run stop table is deliberately retained even after a
clean inventory so a late interface with the same name remains blocked.
Do not recreate the state directory or reuse a stopped run.

## Evidence

- SSM b614aa23-488b-4a36-bb9f-412ff86913dd, exact e311d9f:
  three unit tests passed. A transient systemd service was started with
  ExecStopPost pointing to the exact recovery module inside a separate
  disposable network namespace held by an independent process. After
  SIGKILL of the main service process, systemd executed the stop hook.
  Actual kernel table had four drops. Repeated recovery succeeded, including
  after a dummy interface with the scoped bridge name appeared. Namespace
  and transient service cleaned up; commercial container IDs, start times
  and health unchanged. This demonstrates stop-hook execution and guard
  retention, not a delayed Docker API create or traffic on that dummy link.
- SSM d1b70921-4d58-4573-b581-bc6d3c85bf06 confirmed existing synthetic
  recovery still active/enabled, no live egress state and no audit guard
  left in the host namespace.
- SSM 313e32c0-7c40-44c9-b9e1-29725f7616f3: systemd-analyze verify passed
  for the fixed cleanup-only unit at 6e06822. Unit was not installed/enabled.
  No token access, provider request, commercial firewall mutation or QA
  change.

## Operational integration requirements

The future controller must create and fsync the intent while holding the
exclusive lifecycle lock before any resource creation, and must refuse
existing intent, guard or partially published claim. Wire the cleanup-only
module as ExecStopPost (same fixed paths) after the controller cgroup stops.
Independent kernel lease expiry remains required even if the stop hook
fails. The boot unit is a candidate: review actual nftables/Docker boot
ordering, daemon restart and rule-reload behavior; do not make the commercial
store depend on pilot success. Prove recovery of an actual delayed Docker
create and ensure permanent drops remain until independent quiescence is
established. Do not enable this unit before deployment and boot review.
Actual controller, exact image-bound proxy startup, all guards integrated
together, reader authentication, full synthetic rehearsal and one-shot live
authorization remain required. No existing synthetic claim may be reused.


## Integrated egress lifecycle evidence

The internal EgressLifecycle adapter ties together durable emergency intent,
deny-only installation, an empty kernel lease table, exact nftables JSON rule
and deadline inspection, single-use claim, atomic ordinary allow and final
timed lease grant. It reserves 15 seconds of deadline budget for command
latency and checks observed remaining time after commit. The supervisor
observes egress and invokes emergency closure before any Docker cleanup.
Cleanup failures do not skip other scoped cleanup actions. Existing
synthetic supervision remains supported without managed egress.

SSM 91c438a4-324a-46fe-bad4-c33d5bc313bd passed at exact 0279738:
24 unit tests passed (grant, kernel lease, emergency stop, supervisor).
The checked-in scripts/research_live_egress_lifecycle_lab.py ran in a fresh
disconnected Linux network namespace with actual iptables/nftables:
prepare dual guard, consume a real fsynced synthetic claim, open and verify
the exact timed kernel set, supervise completion, confirm emergency drop
before synthetic cleanup callbacks, reject both same-object and new-object
reopen, and retain the stop table. No external route or real provider
traffic. A dummy interface and synthetic runtime callbacks were used;
this is not an actual Docker provisioner or full pilot rehearsal.
The commercial container identities/start times/health were unchanged
and the host namespace contained no residual audit guard.

The remaining trusted provisioner must own the exclusive lifecycle lock,
provide real runtime/DNS/NAT/identity checks, wire the independent stop hook,
and prove actual scoped Docker cleanup, including delayed create recovery.
No live activation CLI, credential access, production firewall enablement
or new reader session was performed. The boot unit remains a candidate.

# BIF-01B: bounded systemd rehearsal and interruption recovery

The new manual one-shot service has no install target, timer, restart,
supplier credentials, egress grant, or provider requests. It binds the
exact approved synthetic image IDs from run 47883755047; publishes an
independent durable stop intent and installs a permanent scoped stop
before bridge creation; then runs the guarded shape bootstrap and mTLS
denial rehearsal. ExecStopPost independently reconciles after the
controller exits. It closes egress before parsing the shape intent,
checks exact intent hash and binding, removes only owned resources and
known temporary files, preserves the ledger and gate evidence, and
retains both ordinary deny rules and the independent stop. No replay.

## Production evidence (no QA or commercial runtime change)

* SSM 74e2de3a-7e86-448a-a7f5-e8b0b7c05c1d, exact source 98e2976:
  systemd-analyze verify passed. A temporary audit unit with the same
  configuration and isolated source path ran the actual reader image,
  database and proxy. Doctor and mTLS passed, reservation denied, zero
  provider calls; normal ExecStopPost reconciled with Result=success.
* SSM 1cb5bd51-997c-4353-b42a-da89c112f715: separate disposable state and
  audit unit, same controller and recovery, test harness injected SIGKILL
  after actual successful mTLS and before controller cleanup. Expected
  service Result=signal, ExecMainStatus=9. Independent ExecStopPost
  reconciled; exact containers/networks absent, PKI/password absent,
  ledger/marker retained, independent stop verified.
* SSM 064a98c1-2f6a-492f-8888-b12d35f8ff17 at 8ad7b9b: three recovery
  tests passed. Recreated only the empty exact scoped bridge after
  SIGKILL recovery, verified both retained barriers while the bridge
  existed, removed exact bridge, verified absence and barriers again.
  No endpoint or traffic. Audit units removed and daemon reloaded.
  This is a controlled late-bridge recreation, not proof of quiescence
  of all Docker daemon API requests. late_create_excluded remains false.

All three commands verified unchanged commercial container IDs, start
times and health. State and firewall evidence retained. Test units
were never enabled and no permanent production unit was installed.

## Remaining boundary

This completes the normal and interrupted *deny-only* systemd rehearsal.
A real live controller must separately bind an actual approved provider
IP, verify the reader identity, implement the bounded one-shot live
grant, and install/verify independent boot ordering and recovery
before enabling live activity. Do not reuse either rehearsal scope or
sentinel address. Pre-shape crashes preserve unknown private material
for explicit reconciliation; no automatic retries or deletion.

# Versioned systemd transaction rehearsal

PR #279 (28cd55055e98a640f9f83a7246cec3b93a084102) validated a 40-file
commit-bound package and five filesystem rollback scenarios. This next
block uses that artifact on a disposable hosted runner and real systemd.
A synthetic prior enabled/active recovery unit models the prior unit
without importing commercial files. The versioned release is staged
and verified, a durable journal records prior and candidate units and
enablement links, systemd verifies the unit graph, and real enablement
and daemon-reload are exercised. Docker PID and InvocationID must remain
unchanged; no research state or pilot resources may exist. Test four
partial enable failures plus successful installation, idempotent rollback,
and refusal of unexpected unit drift before any rollback changes.
The synthetic legacy unit is removed at the end; journals and staged
release remain until runner destruction.

This is CI-only, not an authorized production installer. It refuses
existing research state, deliberately unlike the production host.
The package digest is calculated from the CI-built artifact and source
is independently compared with the exact checked-out Git commit; this
does not certify external artifact provenance. No full machine reboot,
actual production prior service migration, AWS identity, supplier call,
or firewall reload is tested here. Production rollback requires a
separate review of durable intent, active scopes and guard retention.
No firewall tables or research data are deleted by this transaction.

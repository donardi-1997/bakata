# Commit-bound recovery release and rollback rehearsal

Merged #277 (30213d65874992bd10fff6424e0420aa77b9caf2) proved real
Docker cold admission and selective post-daemon recovery on a hosted
runner. Production SSM b4dbcb12-fb68-4d59-bfd4-b71af601c33d found the
older live-pilot recovery enabled/active, new barriers absent, several
required modules absent, no pilot Docker resources, and healthy store.

The package builds from exact Git objects, not the working tree.
It includes four cleanup-only units and the transitive Python source
closure. The versioned target is /opt/bakata/research-boot/releases/<sha>;
the existing /opt/bakata/research and durable /var/lib/bakata-research
are unchanged. No credential, launcher unit, private data or activation
is packaged. A deterministic ZIP and per-file hashes are verified against
the reviewed commit. The SHA256 printed in CI is the expected archive
digest; a manifest inside an untrusted archive is not independent proof.

Filesystem rehearsal uses a temporary root only, simulates replacement
of the existing recovery unit and addition of three units, preserves
prior bytes/mode and activation link, and injects faults after every unit
replacement. Rollback refuses drift, is repeatable and retains release
and transaction evidence. Imports are tested from staged source. This
is not yet an actual host installer or boot/enable rollback.

Before applying to a disposable real host: verify exact package digest,
root ownership, symlink-free destinations and prior unit/link inventory;
ensure no live identity or research resources; stage release atomically,
validate unit graph and journal prior systemd state; enable guards and
recovery in a separately reviewed transaction. Test full reboot,
failure, firewall reload, and commercial sentinel recovery. Real rollback
must preserve guards while research resources or unconfirmed operations
exist; never remove firewall tables, state or disable the watchdog to
restore service. Production apply requires successful disposable-host
reboot, rollback and explicit availability review. No production or QA
mutation, IAM activation or supplier call is made by this PR.

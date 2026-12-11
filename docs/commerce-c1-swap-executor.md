# C1 swap executor candidate (not wired to production)

The staged executor coordinates actual identity-bound Docker command helpers,
the durable journal and a reviewed backend interface. It does not own the
outer release lock or pointer. A replacement is created stopped, recorded
before attachment and policy promotion, verified, and left with its original
container preserved. The outer executor must confirm success before recovery
can mark the inner transaction committed and retire the exact original.

Recovery is idempotent for recognized inventories. Unknown candidates from a
crash between create and journal record remain latched for reconciliation.
Rollback requires the outer pointer restored first. Full profile verification,
atomic policy write, actual Docker creation with immutable mounts and
transaction label, lock acquisition, terminal archive and startup integration
belong to the backend; none are enabled in production by this PR.

The existing active-C1 release gate remains intact. Tests use a stateful model
and exact-ID command mocks, not a full WordPress installation.

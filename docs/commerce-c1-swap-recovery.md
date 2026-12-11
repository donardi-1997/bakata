# C1 persistent swap recovery contract (candidate, not enabled)

The exact Docker fixture #576 run 48686959377 validated dual-network replacement
and exception rollback. This isolated block adds a root-private durable journal
and a pure recovery decision contract; it deliberately does not execute Docker
mutations, change the release pointer, enable C1 or remove the active-C1 release
gate. No installation authority.

Phases: prepared -> candidate-recorded -> policy-updated -> verified -> committed.
Persist original release, exact old topology policy, original upstream IP,
base network and DB identity before detaching anything. Persist new container
identity before changing the policy. Reopen journal after each fsync. All
operations must use the existing bakata-candidate-ops lock. Before creating the
candidate, give it a transaction-bound label; until a reviewed reconciler proves
its identity, a candidate appearing before its ID was journaled is ambiguous
and must never be deleted automatically. No secret bytes in the journal.

The pure recovery planner emits intents, never shell commands. It blocks unknown
or duplicated identities, foreign policy and network/DB drift. Before committed,
restore previous state only in coordination with the outer release journal.
After committed, verify the canonical runtime and upstream before retiring the
exact old container. The executor must additionally validate image, mounts,
labels, addresses and endpoint membership and ensure no concurrent mutations.
A terminal journal archive/clear, actual Docker actions, activation transaction,
outer commit coordination and SIGKILL/host boot rehearsal are not implemented
here. Existing host packaging and release gate remain unchanged.

Do not install this file in PROD or create its journal directory until the
complete executor and recovery protocol are reviewed.

## Outer release commit binding

The optional C1 transaction ID is persisted by the existing release executor
in every install journal transition, including rollback and reconciliation.
This is not wired into its CLI or any live adapter. The C1 journal now refuses
commit without the exact matching outer success receipt and target pointer.
If the outer receipt is succeeded but the inner phase is verified, recovery
must verify the new runtime, durably record inner commit, then retire the old
ID. Missing, stale, mismatched or reconciliation-required evidence blocks all
actions. The caller must independently validate custody, re-read both journals
and pointer under the existing lock and coordinate activation-marker state.
The execution/retirement hooks and host packaging remain unimplemented.

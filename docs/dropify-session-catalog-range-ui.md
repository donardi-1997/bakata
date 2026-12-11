# Session catalog pilot — range UI candidate

Status: **development only, not authorized for deployment or activation**.

Baseline: read-only inspection of the active MU-plugin on the verified PROD WordPress container (2026-12-11). Source SHA-256 e51be94e564ec8aa3822f7933242c9e1f8108016fcfd0a88f51813b577b8605c. The first branch commit preserves the recovered source; the candidate is deliberately stored under tools/dropify-quarantine, outside any automatically loaded WordPress path.

## Controls and constraints

- The existing option and version remain unchanged. Optional range_start, range_end and paused fields are validated together. Legacy checkpoints remain readable.
- Start explicitly chooses an inclusive end page. The starting page is the next durable checkpoint, not an arbitrary offset. No gaps, rewind, replay or additional provider authorization.
- A range cannot exceed the current approved stage (3, 10, 100, or 1000 pages). Extension remains subject to the original server-only gates.
- Pause persists after any in-flight page completes. Continue is explicit and retains the range. The driver remains browser-side; closing the tab does not run background work. Refresh reads status only.
- Each step carries the exact active range and expected next page. Existing owner/capability/nonce, DB lock, cooldown, reserve-before-I/O, ascending identity checks and archive persistence remain in force.
- A reserved or uncertain checkpoint remains blocked, including the observed 606/1000 state. Do not clear or retry it through this UI.
- The animation reflects the actual browser-driven execution state, not inferred server activity. Progress is measured against the selected range, not a certified provider total. Reduced-motion preferences are respected.

## Validation

Run PHP lint and php scripts/test-session-catalog-pilot.php; run node qa/session-catalog-pilot.mjs with the repository Playwright environment. Both tests use synthetic data and do not contact Dropi. Full CI must pass for the exact candidate before integration; both serial and parallel existing lanes include the tests. Independently review the current isolated/commercial egress contract before any installation. This change does not assert the legacy session reader is authorized under the newer egress architecture.

Any future deployment requires separate review of the active MU-plugin hash, exact current checkpoint, compatibility, reversible installation and explicit authorization. Do not install, reload or activate through the ordinary repository build. No production checkpoint, WordPress option, service, supplier authorization or network policy was changed by this candidate.

## Reservation diagnostics candidate (follow-up to #625, #627)

The installed #625 panel was verified by the operator; the reserved page 607 remains a legacy checkpoint. This follow-up is not deployed. The optional attempt_phase field is written under the existing lock at ordered durable boundaries: provider-unconfirmed, projection-unconfirmed, archive-unconfirmed, checkpoint-unconfirmed. Each phase identifies only the last recorded boundary, not the precise cause, remote request receipt or outcome. An interrupted phase transition can leave an earlier phase; the absence of a later phase is not proof that it never occurred. Legacy reservations report legacy-unknown and are not rewritten by status. A successful checkpoint removes the phase. No raw errors, payloads, credentials or request bodies are exposed. No recovery, retry, scope expansion or state reset action is added. The existing #625 PHP/browser tests are extended to cover each phase and unchanged fail-closed behavior. No CI workflow change.

The historical 607 reservation cannot be retrospectively classified with this feature; issue #627 remains open pending authoritative evidence and transport review. Full BCI and separate deployment approval required for this candidate.

## One-time manual legacy recovery candidate (issue #627)

Development only. A server-side BAKATA_DROPI_CATALOG_LEGACY_RECOVERY array (page, checkpoint_sha256 of PHP serialize of validated checkpoint, expires_at Unix seconds, maximum 24 hours) permits exactly one explicitly confirmed read of an exact legacy reserved page, without starting the range loop. No grant is shipped or activated. Before granting: current archive identity/digest reconciliation, documented provider permission for possible repeated receipt, verified commercial caller admission and separate PROD release approval. The lock, nonce, owner, target authorization, cooldown, identity ordering and existing persistence remain unchanged. The phase transition before I/O consumes the grant, even on failure. A successful recovery advances only one page and enables Start for the next consecutive range. Later-phase reservations remain blocked; automatic retries and future recovery policies are deferred. PHP and browser fixtures exercise rejected grants, successful single read, and failure without retry; Full BCI required for exact candidate. No PROD or provider action performed by this change.

## P0 page 607 bounded split recovery (candidate, no grant shipped)

Observed on 2026-12-11: page 607 shows no rows in native Dropify while page 608 renders rows. The authorized one-time recovery failed at provider-unconfirmed and checkpoint stayed 606/6060. A 512 KiB C1 response cap is a hypothesis only, not proof. This candidate preserves C1 and normal page size. A separately approved server-side BAKATA_DROPI_CATALOG_SPLIT_RECOVERY grant (page, checkpoint_sha256 of the exact current serialized failed checkpoint, expires_at max 24h) enables two explicit reads of five rows at offsets 6060 and 6065, respectively. First half is validated and staged privately with its original capture time, without incrementing checkpoint or writing archive. Second half requires another click after the existing cooldown, same grant, correct phase and strictly increasing IDs. Both halves are persisted as one archive batch with their own timestamps, then checkpoint advances exactly one page. Any failure blocks further attempts; no automatic retry or skip. A short half is not completion. Model errors are classified into finite transport/integration/invalid-response/HTTP code/unclassified categories, no raw payload or exception. Scope 10,000 unchanged. Before deployment: exact Full BCI, fresh archive/checkpoint reconciliation, provider/operator permission for two five-row reads, separate production approval. No provider requests or runtime changes by this PR. The offset catalog remains mutable, so this is not a snapshot guarantee.

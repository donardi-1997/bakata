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

## Consolidated C1 recovery candidate (2026-12-11)

The #626 stabilization candidate aa4f15fa is reconciled with main 94d93773 by #629 (merge e9bde0b2 in the isolated integration branch, not main). The historical C1 session pilot under infra/commerce-proxy/mu-plugins had the same projection and persistence helpers but older session controls. Both source locations now contain the exact #628 deployed blob 1a71877c5b06f435636c7951fe27ca52d2d51c9a; CI enforces byte parity and runs the original real-decoder projection fixture plus the explicit-range 100/1000/10000 synthetic workflow fixtures. No new production packaging or activation is authorized. Do not load both paths as MU-plugins. Preserve reserved legacy checkpoints.

Earlier C1 production HTTP parity evidence in docs/commerce-c1-prod-http-parity-2026-12-11.md demonstrates successful catalog calls at that time, not readiness after the page 607 interruption. #574 and #626 are preserved as historical candidates; #586/#623 runtime/boot gates remain separate and have not been integrated here. A single operator coordinates the work; mandatory evidence and authorization gates still apply. Full CI of the new head, review of all candidate changes, actual transport admission and #627 reconciliation remain pending. No provider traffic or production changes in this increment.

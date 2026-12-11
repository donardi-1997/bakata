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

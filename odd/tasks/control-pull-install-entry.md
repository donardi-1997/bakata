# Control host-pull entry: `release.install` dispatch

Objective: wire `release.install` into the Control host-pull entrypoint on top of the existing `release_host_pull.dispatch_host_pull`, without weakening the closed-bundle, double opt-in or SSM-free protections.
Branch: `odd/ssm-exit-consolidation-20261219` (isolated worktree `%TEMP%\opencode\bakata-ssm-consolidation`).
Delivery strategy: `ask-on-risk` (nothing is published or merged in this block).
Test runner: `python scripts/test_bakata_ops_pull_entry.py` + targeted suites; `python scripts/bci.py fast` during development; Full CI only at block close.

## Specs

- **S1 — Install mode really wired.** The entrypoint supports a `release.install` dispatch mode by reusing `release_host_pull.dispatch_host_pull(operation_type=RELEASE_INSTALL, ...)`; no parallel reimplementation of the dispatcher, latch or grant logic. User: «Cablear release.install en el entrypoint de Control, si realmente falta.»
- **S2 — Closed install bundle with latch/reservation/grant context.** The install bundle is a closed schema: it carries the latch/reservation/grant context required by the dispatcher and rejects unknown or missing fields before any write. User: «especificar el bundle cerrado con contexto de latch/reserva/grant».
- **S3 — Negative proof.** With a missing/invalid intent writer or latch, or a missing/mismatched pull grant (including a rollback grant that does not bind), no write is performed and the result is blocked/failed closed. User: «su prueba negativa».
- **S4 — Offline tests.** Deterministic offline unittest coverage in the isolated worktree; BCI Fast during development; Full CI reserved for the end of the whole block. User: «con tests offline en el worktree aislado»; «Ejecuta pruebas específicas y BCI Fast durante el desarrollo. Reserva Full CI para el cierre del bloque completo.»
- **S5 — Existing behavior preserved.** `release.stage` and `observe` modes, their closed bundles, the SSM sender rejection and the double opt-in remain unchanged, with their existing tests still green. User: «Conserva BCI y las protecciones esenciales.»
- **S6 — No environment or permission changes.** No AWS or production operations, no permission widening, no publication or merge. User: «No modifiques AWS ni producción, no amplíes permisos y no publiques ni fusiones cambios.»

## Assumptions

- A1: The latch, install pins, coordinator/case pin and optional rollback grant can be supplied as read-only inputs (paths) by the workflow, following the existing `--plan`/`--bundle` style. To be confirmed by the read-only map.
- A2: The reservation/latch writes are performed by the dispatcher through `intent_writer` (a `dispatch_latch.DispatchLatch`); the entrypoint only constructs it from the workflow-provided client/session.

## Tasks

- [x] T1: map the required context and existing test fixtures (delegated read-only explorer).
- [x] T2: extend the entrypoint with the install mode and the closed bundle (S1, S2) — `scripts/bakata_ops_pull_entry.py`: `--operation stage|install`, `INSTALL_BUNDLE_FIELDS`, `execute_install`, `Workers`.
- [x] T3: add positive and negative offline tests (S3, S4) — `scripts/test_bakata_ops_pull_entry.py`: 35 tests OK; `InstallEntryTests` covers closed bundle, staged-candidate requirement, mismatched/unreadable/absent grant, rollback, SSM sender, tampered receipt, all zero-write.
- [x] T4: re-run stage/observe suites and BCI Fast (S5, S6) — `test_bakata_ops_host_pull.py` 72 OK; `bci.py fast` 78 pass, 5 skip, 0 fail. Full CI not run (block not closed).

## Log

## Log

- L1 (verbatim user request, 2026-12-19): «Cablear release.install en el entrypoint de Control, si realmente falta.» … «Trabaja exclusivamente en el worktree aislado. Ejecuta pruebas específicas y BCI Fast durante el desarrollo. Reserva Full CI para el cierre del bloque completo.» … «No modifiques AWS ni producción, no amplíes permisos y no publiques ni fusiones cambios.»
- L2: Prior facts already established: `ops-deploy.yml:205` dispatches stage only; the entry supports stage/observe with closed bundles; `dispatch_host_pull` already implements install when given `install_pins`, `latch`, `coordinator`, `case_pin`, `intent_writer` and optional `rollback_grant` (`release_host_pull.py:1488-1525`). H-2 is already implemented (49bd973d contained in 8bad23a7, 16/16 tests) and was not duplicated.
- L3: Guard fix from the previous round kept: `scripts/test_bci_host_agent_target.py` allows only exact documented mirrors; negative control proved a rogue file still fails (19/19 green otherwise).
- L4 (2026-12-19): Session-scope verification. `host_pull_slot_writer.session_policy` (infra/iam/bakata-prod-dispatcher.proposed.json:203-242) only allows the slot/artifacts/approvals keys, and the identity fence Deny statements (:248-284) apply to `bakata:purpose=release-pull-slot-writer`, so install cannot read the latch/dossier nor CAS the intent under that session. The trust policy already admits five purposes (:36-42) and the role inline policy already allows latch read, dossier read and latch CAS (:66-74, :133-141, :183-199). `boto3_session_factory` (scripts/bakata_ops_pull_entry.py:308-325) does NOT narrow per purpose: the caller decides the session policy. Minimal delta (decision, not applied): add reviewed session-policy subsets for `release-pull-grant-reader` (reads) and `release-pull-intent` (CAS) and build those sessions in build_workers; no new role, no permission widening.

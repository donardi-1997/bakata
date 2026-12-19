# MVP technical blockers: pins, verifier/observer, A12-4 reconciliation, entrypoints

Objective: close the indispensable offline blockers for the SSM-exit MVP without touching AWS or production, without duplicating existing implementations, and without simulating independence or approvals.
Branch: `odd/ssm-exit-consolidation-20261219` (isolated worktree `%TEMP%\opencode\bakata-ssm-consolidation`, HEAD `13e4e716`).
Delivery strategy: `ask-on-risk` (nothing is published or merged in this block; Full CI once at block close).
Test runner: `python scripts/test_bci_host_agent_ed25519.py`, targeted suites; `python scripts/bci.py fast` during development.

## Specs

- **S1 — Cryptographic pins per the current contract.** User: «Integración de los pines criptográficos conforme al contrato vigente.» Acceptance: a deterministic projection from Control's own signed registry document to the `release_dual_approval` `pinned_keys` layout `{role: {key_id: {public_key_b64, fingerprint, revoked, valid_from, valid_until}}}` for `owner`, `verifier`, `observer` and the `host-identity` exclusion list; validity and revocation copied exactly so `host_agent_ed25519.registry_matches_pins` accepts it bidirectionally; `release_pull_closeout` can consume it; offline unit tests, no AWS.
- **S2 — Prepare the existing verifier/observer components.** User: «Preparación de los componentes verifier/observer existentes.» Acceptance: no reimplementation; run their existing suites, confirm `host_agent_verifier.py`, `host_agent_observe.py` and `host_agent_observer.py` are present and tested, and record the real gap (units/installation, operator act) in this document.
- **S3 — Reconcile A12-4 preconditions with registered MVP decisions.** User: «Reconciliación de las precondiciones A12-4 con las decisiones MVP ya registradas.» Acceptance: the table below; no administrative windows, no artificial `T0`, sandbox validity authorized until the objective completes with a USD 5 accumulated cap; technical limits, cryptographic validity and durable evidence preservation kept.
- **S4 — Verify pending entrypoints without duplicating.** User: «Verificación de los entrypoints pendientes, evitando duplicar implementaciones existentes.» Acceptance: read-only audit of the pull entrypoint, closeout and recovery entrypoints; the real gap recorded, not reimplemented.
- **S5 — Invariants.** User: «Mantén la separación de identidades y no simules independencia ni aprobaciones.» «No modifiques recursos AWS ni producción durante esta fase.» «Utiliza SubQ Savant Free Max como modelo principal y Claude Sonnet únicamente para revisiones críticas justificadas.» No identity reuse, no fabricated PASS, no AWS mutation.

## A12-4 reconciliation (S3)

Registered owner decisions (`#8`, `#13`): ODD is the method; no administrative windows or manual extensions; keep technical limits and essential protections; avoid redundant documentation; SubQ is the principal model; Full CI once per development block; an owner decision is not technical accreditation.

| A12-4 item (docs/a12-4-readiness-and-t0.md §5) | Reconciled reading |
|---|---|
| `ACT-SBX-EXTEND` / 19:41Z deadline / cost decision | **No longer a decision.** The sandbox is authorized until the objective completes, capped at USD 5 accumulated. No calendar extension is requested. The technical/cryptographic limits and durable evidence export stay. |
| `T0 ≤ 14:56Z` / T0 target | **Removed as an administrative window.** No artificial T0 or schedule. The A-12 window opens only when the technical preconditions are met, within sandbox validity. |
| Firma 1 scope O-1/O-2/O-3 | Still an owner signature act. O-1 remains technically blocked by BC-1…BC-3 (dispatch/closeout wiring, Host `recover()`, closeout trust); O-2 observe-only remains the only reducible scope. |
| H-1 / H-2 | H-1 fix is contained in `13e4e716`; H-2 is validated by existing evidence (owner statement, not re-explored). |
| Owner decision vs accreditation | Signing or choosing a scope never substitutes evidence: rows A12-1…A12-8 stay unaccredited until measured in the window. |

Remaining true preconditions (technical, not administrative): P-10 homonymous verdict for the exact SHA; PA-7b reading identities/attestor host; real pinned keys; observe publication; C8 GA gates; pre-window broker gates (IV-5 repeat, A-5 negatives, N5/N6); P-9 initial slot; L4-RETAIN cleanup.

## Entrypoint audit (S4)

| Entrypoint | State at `13e4e716` | Gap |
|---|---|---|
| `scripts/bakata_ops_pull_entry.py` | Supports `stage`, `install` (`--operation`) and `observe` (`--observe-profile`) through `release_host_pull.dispatch_host_pull`/`dispatch_host_observe` | none in the entrypoint |
| `.github/workflows/ops-deploy.yml` | Host-pull job invokes the pull entry with the default `stage` only | install/observe jobs not wired (CI/delivery change; needs Full CI, not this offline block) |
| `scripts/bakata_ops_closeout.py` | Closeout entry exists (`main_pull`→`execute_pull`→`pull.close`) | role trust/session (BC-3), pinned keys (S1) |
| `infra/ops-control/release_recovery_coordinator.py` | Exists | Host `recover()` (BC-2) is separate |

## Tasks

- [x] T1: reconcile A12-4 with the registered decisions and record it (S3) — this document, table above.
- [x] T2: project the Control registry onto `pinned_keys` with RED→GREEN tests (S1) — `infra/host-agent/host_agent_ed25519.py` (`control_pins_from_registry`), `scripts/test_bci_host_agent_ed25519.py` (`ControlPinsFromRegistryTests`, 5 tests; file 88/88 OK).
- [x] T3: run the existing verifier/observer suites and record the real gap (S2) — `scripts/test_bci_host_agent_verifier_observer.py` 29/29 OK; `scripts/test_offline_key_ceremony.py` 28/28 OK; closeout pull + review OK. Real gap: no `bakata-attest-verifier@`/`bakata-attest-observer@` units in the package and no attestor-host installation (operator act, not code duplication).
- [x] T4: entrypoint audit recorded above (S4).
- [x] T5: `python scripts/bci.py fast` completed with exit 0 and no failing step; grouped remaining decisions in the session report (S5).
- [x] T6: BC-2 verified as already implemented, not a new blocker: `infra/host-agent/host_agent_rollback.py` finishes `switching`/`verifying` through `bakata_prod_release_executor.recover`, performs the `reconciliation-required` cleanup and attests terminal journals; `scripts/test_bci_host_agent_rollback.py` 22 tests OK (1 skipped).
- [x] T7: BC-8 remnants merged locally after a bounded audit: `5c7fb8dd` (canonical RFC2253 subject in CS-1B-3I scripts, 2 lines) and `3ca691c9` (CS-1B-4 latch IAM addendum + 239-line test). Merge commits `67e270a1` and `f8cfa79c`; latch addendum 12/12 OK.
- [x] T8: pins block committed as `338e4732` after the independent Claude Sonnet verification (PASS, no blockers).
- [x] T9: Full CI of the consolidated HEAD after the owner-authorized push: run `50516452644`, **success**, SHA `f8cfa79c3843f489327aa0cdc8c6a80a821aa998`, attempt 1 (`gh workflow run ci.yml --ref odd/ssm-exit-consolidation-20261219`). The branch is published at the validated SHA; no merge to main, no production deploy, no AWS permission change.
- [x] T10: BC-1 wired: `.github/workflows/ops-deploy.yml` gains `operation` (stage/install/observe) and `observe_profile` inputs; the host-pull step builds the exact entrypoint arguments (`--operation install` or `--observe-profile`, never both) and stays input-via-env. Evidence: YAML parses; `scripts/test_bakata_ops_deploy.py` 13 OK; `scripts/test_bakata_ops_ssm.py` 45 OK; commit `4b8b9673`; Full CI run `50517599000` **success** for `4b8b9673`.
- [x] T11: Cryptographic custody verified BEFORE asking for a new ceremony: `%USERPROFILE%\Documents\Bakata-KeyCustody\block-c8-sandbox-v2` already holds owner, verifier, host-identity and observer keys (public bundle + sealed custody + signed registry/anchor/floor, validity ≈7 days). Real `pinned_keys` generated offline from its signed registry (`owner-keys.json`) with `control_pins_from_registry`; `registry_matches_pins` matched owner/verifier/observer 1 each. Output (operator material, outside the worktree): `%TEMP%\opencode\ssm-exit-pins\pinned-keys.json`. No new key ceremony required for the sandbox block.
- [~] T12: BC-3 closeout trust: trust policy already existed; broker issuance statement, `release-pull-closeout` session-policy mapping and `main_pull` consuming the broker-issued session are done (`e9e47632`, `a07aa973`). Remaining: broker Lambda handler deployment and applying the IAM delta in AWS (owner act).
- [x] T13: BC-3 broker issuance prepared and published: `bakata-control-pull-session-broker.proposed.json` now allows assuming `BakataControlProductionCloseout` only with the sole tag `bakata:purpose=release-pull-closeout` from the exact broker function; new negative test covers spoofed tag keys, wrong purpose and wrong source function. Evidence: RED observed then GREEN; `test_bci_host_agent_release_policy.py` 9 OK; `test_bakata_ops_release_ledger.py` 124 OK; commit `e9e47632`; Full CI run `50518788969` **success**.
- [x] T14: BC-3 code side completed: `bakata_ops_closeout.closeout_session()` refuses to assume the Closeout role directly and uses only the ambient broker-issued session (RED→GREEN, new `scripts/test_bakata_ops_closeout_session.py` 3 OK); closeout pull + review OK; broker map now includes `release-pull-closeout`; commit `a07aa973`; Full CI run `50519795904` **success**.

- [x] T15: AWS reconciliation (read-only, 2026-12-19): broker Lambda `Active` (modified 18:58Z), Closeout trust = broker only with sole tag `release-pull-closeout`, inline `ProductionCloseoutCustodyOnly` present, Lightsail 22/tcp only `181.55.70.30/32`. T12 closed except the live ceremony. Engram dictamen #17 items B4 superseded.
- [x] T16: PA-7b host side: identity tokens fixed to `svc-*` (code token forbids `:`), `host_agent_attest_entry.py`, `host_agent_attest_provision.py`, two `bakata-attest-*@.service`; RED (4 ERROR/3 FAIL) then GREEN 12 + 8 tests; package 69 OK; verifier/observer 29 OK on WSL; `systemd-analyze verify` rc 0 (WSL Ubuntu-24.04); commit `25765c37`. Independent review could not run (subagent provider error: SSO expired); self-review recorded in Log L12.
- [~] T17: anchor renewal DONE by the owner (ledger_seq 2, chain verified offline, installed on the sandbox in both registry copies, hashes read back). Remaining: K2 + PA-7b act on host, GA-4, GA-10 automated rehearsal, GA-11 signature (`docs/c8-ga11-acta.md`). Host read 2026-12-19T20:10Z: SSM agent active/enabled (not masked), the 8 inert units disabled, one release `5d6b2a1e…` in `/srv/bakata/releases`, no `/usr/local/sbin/baketa-prod-release` wrapper and no `/usr/local/lib/bakata` runtime package, no attestor host.
- [~] T19: PA-7b host side deployed INERT on the sandbox (2026-12-19 ~20:30Z): package of `710404d0` (sha256 `0a4d160b…0104`, 48 files, manifest check 0 mismatches on host) extracted to `/opt/bakata-host-agent-710404d002bf-0a4d160b6aea`, `/opt/bakata-host-agent` now a symlink to it (previous dir kept as `/opt/bakata-host-agent.prev-3539743d`), attest provisioning applied (users `bakata-verifier`/`bakata-observer`, `/etc/bakata-attest/<svc>/custody` 0700, inbox root 0755, outbox 0700), 2 attest units installed and `systemd-analyze verify` rc 0 (package verify of all 10 units rc 0 in WSL). Nothing enabled/started; SSM still active; current release unchanged. OPEN DECISION: design C1 requires verifier/observer keys on an attestor host DISTINCT from the executor; the users now exist on the executor host and MUST hold no keys until the owner decides the key host (no key was generated).
- [x] T21: GA-4 PASS (2026-12-19): owner ran the local check and ratified `SHA256:fKote/apz6R5bUg7twnYiBchZlaTa7E4p0dHXAJoW6A` + path `C:\Users\25fel\.ssh\LightsailDefaultKey-us-east-1.pem`; read-only contrast with sandbox `authorized_keys` (ubuntu and root) shows the same fingerprint. K2 ratified by owner as sandbox-only deferral of attestor-host independence; SC-1 NOT satisfied. Commit `4fe87341`/`1e9093c7`.
- [~] T22: A12-4 functional accreditation via the real pull path. Gap closed: `scripts/owner_sign_host_approval.py` (+7 tests, commit `1e9093c7`) emits `bakata-host-agent-signed-approval-v1` (stage/install/observe) and proves it against Control `_approval_document` and Host `owner_approval.verify` before writing; `owner_sign_approval.py` remains the Control dual-approval row only. Rollback pull (two distinct persons) and E-CLOSEOUT (observer distinct) stay NOT accredited: one human exists, no simulation; alternatives require an owner decision with its own cryptographic gate. Pending: independent review of the signer, pull-path precondition map (explorer ses_d70079fc), implementation, owner signature batch, window run, Full CI at block end.
- [x] T20: GA-10 automated rehearsal executed on the sandbox (2026-12-19 20:12:19Z–20:12:31Z): `scripts/ga10_rehearsal.py` + `scripts/ga10_host_run.sh` (commit `df3709a5`, 2 tests OK in WSL; written together with the test, so no separate RED observed). Explorer finding: the direct cycle needs NO owner signature (pull path only); so there are no owner-signed approvals in this block except the final GA-11 acta. Evidence in `D:\Bakata-Evidence\ga10-20261219T201219Z\`. Scope pointer+journal (no Docker/WordPress on the sandbox).
- [x] T18: Full CI of the block head `a0dbd1f0` (after the Sonnet review fix: outbox reserved before signing, request bound to `%i`): run `50532925221` **success**, attempt 1; SHA sealed in `docs/c8-ga11-acta.md`. GA-6 ratified (API-channel equivalence); GA-10 authorized as an automated rehearsal. Owner key found at `D:\Bakata-KeyCustody\c8-owner-custody`; anchor renewal command delivered.

## A12-4 operational review (prepared for the owner; nothing executed)

| Act | Scope | Affected resources (sandbox only) | Risk | Permissions needed | Rollback |
|---|---|---|---|---|---|
| `ACT-C8` | GA-3…GA-11 rehearsal and acta | sandbox firewall rule /32, SSH key, console policy, lock/restore, SSM-masked recovery | sandbox lockout; mitigated by the console path | sandbox IAM/EC2 acts + owner SSH; never PROD | remove the firewall rule, revoke the rehearsal credential, restore SSM |
| `ACT-A12-MASK-SBX` | stop and mask `amazon-ssm-agent` between `T_MASK` and `T_CLOSE` | sandbox SSM agent | losing SSM access during the window (intended: no SSM dependency) | sandbox root via SSH | `unmask` + `start`; restore credentials |
| `ACT-A12-OBSERVE` | one approved `observe/host-health` | pull slot, broker, sandbox units | any management SSM call inside the window is `unresolved`; poller renewal (H-1) | broker-issued sessions only | stop `.path`, poller, executor |
| `ACT-A12-DEPLOY/-ROLLBACK/-CLOSEOUT` | install, two-signature rollback, ledger closeout | install units, latch, ledger, Closeout role | install has no undo (rollback path); latch reset is forbidden | broker-issued Closeout session (now code-supported) | AE-4 rollback release; if it fails, STOP and independent channel |
| IAM delta (broker → Closeout) | apply the reviewed proposed JSON | `BakataControlPullSessionBroker` inline policy | an over-broad tag would confuse sessions; pinned by exact tag/condition tests | IAM change in AWS (owner) | restore the previous inline policy |
| PA-7b | attestor host, reading identities, observation user | IAM identities, attestor host | an over-privileged reader could see evidence | IAM create/attach (owner) | detach and delete the identities |

### Material authorizations still pending (grouped)

1. **AWS IAM application**: broker → Closeout delta and PA-7b identities (owner AWS act).
2. **Sandbox C8 act and A-12 act signatures** (Firma 1/2 with the owner key).
3. **Broker Lambda handler deployment**.
4. **Window execution** (owner present, signed sheet).

### Prepared cryptographic participation (owner, personal)

Existing custody: `%USERPROFILE%\Documents\Bakata-KeyCustody\block-c8-sandbox-v2` (owner, verifier, host-identity, observer; sealed custody; signed registry/anchor/floor). Exact CLIs:

- Verify/restore custody (output outside any git worktree): `python scripts/offline_key_ceremony.py --out <OUT> --verify-restore --custody-dir <CUSTODY>`
- Re-sign the registry if the 7-day validity (~2026-12-26) must be extended: `python scripts/offline_registry_sign.py --owner-custody <OWNER_CUSTODY> --public <PUBLIC_DIR> --out <OUT> [--previous <REGISTRY>] [--valid-days N]` (passphrase prompted, never passed on the command line).

Gap: there is no CLI yet to render/sign an approval payload for the owner (only `release_dual_approval.signing_message`); building it is the next autonomous step so the owner only supplies the passphrase/signature.

## C8 rehearsal runbook (prepared 2026-12-19; owner review)

Preconditions: `ACT-C8-REHEARSAL-SBX` written authorization, C8-AMD-1 ratified, GA-9 declaration. Sandbox `bakata-sbx-c8-sandbox`; gateway `ubuntu@3.89.147.155`; key `$HOME\.ssh\LightsailDefaultKey-us-east-1.pem`.

| Gate | Who | Procedure | Expected | Status |
|---|---|---|---|---|
| GA-3 | autonomous | `aws lightsail get-instance-port-states --instance-name bakata-sbx-c8-sandbox` | 22/tcp only the owner /32 | **PASS** 2026-12-19 (`181.55.70.30/32`) |
| GA-4 | owner | key fingerprint + custody record | matches the authorized print; custody path registered | command not in docs |
| GA-5 | owner | `ssh -i $KEY -o IdentitiesOnly=yes -o BatchMode=yes ubuntu@3.89.147.155 'id; hostname; systemctl is-enabled amazon-ssm-agent; readlink -e /srv/bakata/current'` | `ubuntu`, `ip-172-26-6-183`, `enabled`, release path; record `t_ssh` | **PASS** 2026-12-19 |
| GA-6 | owner | browser console session with a shell prompt; console identity independent of `BakataProdSSMRole` | sanitized capture + `t_console` | command not in docs |
| GA-7 | owner | block SSH on purpose, restore from the Lightsail console, verify with a new GA-5 | `t_lockout`, `t_restored`, transcript | command not in docs |
| GA-8 | owner | persist UTC marks from the rehearsal | `recovery_minutes <= 60` (access <= 30 if ratified) | command not in docs |
| GA-9 | owner | written availability declaration before `T_MASK` | dated signed declaration | not signed |
| GA-10 | owner | via SSH/console: `recover()`, install and rollback of two exact releases, `unmask`; SSM `inactive`/`masked` throughout | sanitized journal, `readlink -e`, SSM state, times | command not in docs; depends on the broker session (proven) and the Host units |
| GA-11 | owner + me | acta with Annex B, signed by titular and owner, declaring the substitute not available | signed acta + evidence index | draft pending |

PA-7b host-side (observation user, oneshot units): not prepared; the unit names and users must be taken from the P-10 design before writing the script, then reviewed.

## Log

- L1 (verbatim user request, 2026-12-19): «Corrige la interpretación de las decisiones anteriores del propietario. La vigencia administrativa del sandbox está autorizada hasta completar el objetivo, con presupuesto acumulado máximo de USD 5. No solicites nuevas extensiones por calendario. Conserva los límites técnicos, la vigencia criptográfica y la preservación durable de evidencia. No establezcas ventanas administrativas ni horarios T0 artificiales. Continúa con el desarrollo offline indispensable para cerrar los bloqueos técnicos del MVP: integración de los pines criptográficos conforme al contrato vigente; preparación de los componentes verifier/observer existentes; reconciliación de las precondiciones A12-4 con las decisiones MVP ya registradas; verificación de los entrypoints pendientes, evitando duplicar implementaciones existentes. Mantén la separación de identidades y no simules independencia ni aprobaciones. Utiliza SubQ Savant Free Max como modelo principal y Claude Sonnet únicamente para revisiones críticas justificadas. Actualiza todowrite conforme avances. Agrupa las decisiones materiales restantes. No modifiques recursos AWS ni producción durante esta fase.»
- L2 (2026-12-19): owner decisions recovered from Engram `#8`/`#13`; A12-4 doc §5 reconciled as above. Sandbox Lightsail `bakata-sbx-c8-sandbox` is `running`; no TTL is exposed by the API, so validity is an operational authorization, not an AWS auto-deletion.
- L3 (2026-12-19): entrypoint audit: pull entry already implements `stage`/`install`/`observe`; the workflow only wires `stage`. Verifier/observer programs and `scripts/test_bci_host_agent_verifier_observer.py` already exist; no systemd units for `bakata-attest-verifier@`/`bakata-attest-observer@` exist in the package.
- L4 (2026-12-19): RED observed (`AttributeError: control_pins_from_registry`) then GREEN: 3 new tests, 86/86 ed25519, 29/29 verifier/observer, 28/28 key ceremony, closeout pull + review OK, `bci fast` exit 0. No AWS calls, no production change, no permission widening, no identity reuse: the projection only reshapes Control's own signed registry and the host-identity entries stay an exclusion list, never a trust root.
- L5 (2026-12-19): Independent verification by Claude Sonnet 5.5 (`claude-agent/sonnet`): PASS on S1–S4 and S5, zero blockers; unverified by it: closeout suites (run by the parent), `bci fast` (skipped by instruction) and live closeout consumption. Its two advisory regression tests were added (`host-identity` exclusion-only; tampered validity rejected): file now 88/88 OK. No production or AWS change.
- L6 (2026-12-19, autonomous block): BC-2 is already implemented in the tree (`host_agent_rollback.py`); its 22-test suite is green, so the historical "NO-EXISTE" row is not reopened. BC-8 remnants merged (`67e270a1`, `f8cfa79c`) and their tests pass. Consolidated HEAD `f8cfa79c` revalidated with `bci fast` exit 0. No AWS calls, no push, no production change. Full CI cannot be dispatched until the owner pushes the consolidated commit; the sandbox window still depends on owner-gated items (C8 act, real key ceremony/pins, PA-7b identities).
- L7 (2026-12-19): Owner authorized publishing the consolidated branch and Full CI on the exact candidate SHA. Pushed `13e4e716..f8cfa79c` to `origin/odd/ssm-exit-consolidation-20261219`; dispatched `ci.yml` once: run `50516452644` **completed with success** for `f8cfa79c` (attempt 1). Candidate validated. Remaining work is owner-gated: C8 act and Firma 1 to open the A12-4 window, real offline key ceremony/pins, PA-7b attestor identities; no merge to main, no deploy, no permission change.
- L8 (2026-12-19): BC-1 closed and published: ops-deploy.yml wires install/observe; tests 13+45 OK; commit `4b8b9673`; Full CI run `50517599000` **success**. Custody reconciled from existing Engram/filesystem evidence: `block-c8-sandbox-v2` already has the four keys plus a signed registry/anchor/floor, so no new ceremony is requested; real pins were projected to `%TEMP%\opencode\ssm-exit-pins\pinned-keys.json` and bind bidirectionally. BC-3 remains (closeout trust; applying it to AWS is an owner act). No production or AWS change; USD 5 sandbox budget untouched.
- L9 (2026-12-19): BC-3 increment: the closeout role trust already existed and was tested; the missing piece was the broker's issuance statement. Added it with the exact sole purpose tag and source-function condition, plus a dedicated negative test. Suites 9/9 and 124/124 OK; commit `e9e47632`; Full CI run `50518788969` **success**. Remaining BC-3: selecting the closeout session policy in the broker contract and changing `main_pull` to consume the broker-issued session (code), then the owner applies the IAM delta in AWS.
- L10 (2026-12-19): BC-3 code side closed: `session_policy_documents["release-pull-closeout"]` mapped to the reviewed closeout inline policy; `bakata_ops_closeout.closeout_session()` no longer assumes the role directly (the broker-only trust would deny it) and fails closed unless the ambient session is exactly `BakataControlProductionCloseout`. New suite 3/3 OK; closeout pull OK; review 25/25; release policy 9/9; ledger 124/124. Commit `a07aa973`; Full CI run `50519795904` **success**. Remaining: deploy the broker Lambda handler and apply the IAM delta in AWS (owner act), then the A12-4 window.

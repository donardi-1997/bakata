# A12-4 production transition: remaining gates for the pull path

Status 2026-12-20: **planning record. Nothing here is executed and production is
untouched.** It does not restate the general production-readiness documents; it
lists only what the SSM-exit / pull path still needs to move from the sandbox
accreditation to PROD.

Sources: `docs/c8-ga11-acta.md` (candidate, sandbox evidence, preconditions),
`docs/a12-4-readiness-and-t0.md`, `docs/aws-operational-readiness.md`,
`docs/qa-production-promotion.md`, `docs/qa-production-release-runbook.md`,
`docs/host-pull-closeout-and-recovery.md`,
`docs/broker-unit-and-a12-window.md`, `docs/c8-amendment-single-owner.md`,
`docs/a12-unipersonal-deviations.md`, `docs/bba-acceptance-matrix.md:34`,
`odd/tasks/mvp-technical-blockers.md` L10, L19-L27.

Legend: **DONE** with evidence; **OWNER ACT** (the owner must act in AWS or with
custody); **SECOND SIGNER**; **LIVE TEST** pending; **UNVERIFIED** in this block.

## 1. Code and candidate

| Item | Status | Evidence |
|---|---|---|
| Consolidated candidate and Full CI | **DONE** | `48cdd6ef`, run `50666664868`, success, attempt 1 (`c8-ga11-acta.md`) |
| Branch merged to main / release created | OWNER ACT | not merged; ordinary repository policy |
| Offline suites of the pull path | **DONE** | block battery 2026-12-20: 45+6+7+15+7+7+10+30 tests OK, `bci.py fast` exit 0 |

## 2. Control side (IAM, broker, closeout)

| Item | Status | Evidence |
|---|---|---|
| Broker Lambda deployed | **DONE** | `Active`, modified 2026-12-19T18:58Z (acta) |
| Closeout role trust and session policy | **DONE (code)**; broker handler deploy OWNER ACT | L10; `session_policy_documents["release-pull-closeout"]` |
| IAM delta for grant-reader / intent sessions | OWNER ACT | L10, L21; `infra/iam/bakata-control-pull-session-broker.proposed.json:73-74` |
| PA-7b attestor identities (verifier/observer) | OWNER ACT | acta: host side done, IAM/host pending |
| Ledger exists before the first closeout | OWNER ACT / setup | `docs/host-pull-closeout-and-recovery.md` §7.7 |

## 3. Host side (PROD)

| Item | Status | Evidence |
|---|---|---|
| boto3 supports `PutObject IfNoneMatch` | **BLOCKED in PROD** | PROD image has boto3 1.34.46 (`bba-acceptance-matrix.md:34`): any pull claim fails with `claim-not-owned` until >= 1.35 |
| Runtime package, support scripts, install/observe units | UNVERIFIED on PROD | sandbox versions exist; PROD install state not read in this block |
| Owner trust, anchor, registry, floor on PROD | UNVERIFIED; requires real custody ceremony | sandbox has them under `/etc/bakata/host-agent` and `/etc/bakata-sbx/registry` |
| Rescue channel and RTO on PROD | UNVERIFIED | GA-7/GA-8 accredited in the sandbox only |
| Credential custody (agent credentials, executor/poller files) | UNVERIFIED on PROD | sandbox layout documented in the dossier |

## 4. Signatures and people

| Item | Status |
|---|---|
| Gen16 extraordinary grant (owner + verifier purposes) | SECOND SIGNER or ratified deviation D-1 |
| Rollback release (two approvals of distinct persons) | SECOND SIGNER or ratified deviation D-2 |
| Closeout observer distinct | SECOND SIGNER or ratified deviation D-3 |
| Final A-12 acta signed by a non-implementer | SECOND SIGNER or ratified deviation D-4 |
| Two persons at window opening | SECOND SIGNER or ratified deviation D-5 |
| Owner ratification of GA-11 and of each deviation | OWNER ACT |

## 5. Live validation before PROD

| Segment | Sandbox evidence | LIVE TEST remaining |
|---|---|---|
| observe by pull | **PASS** (obs8; obs14 re-ran the flow) | no |
| stage by pull (A12-8) | offline fixture and prepare CLI **DONE**; §3.7 live gate pending | yes: two real UIDs, root cache, composite artifact |
| install by pull | code and preparer **DONE**; live blocked | yes: needs the grant |
| rollback by pull | code and plan CLI **DONE**; live blocked | yes: needs two approvals |
| closeout by pull | code **DONE**; live blocked | yes: needs the observer |
| RTO / rescue by independent channel | GA-7/GA-8 sandbox | yes on PROD |

## 6. Order of acts (proposed)

1. Ratify deviations or designate the second person (§4).
2. Apply the IAM delta and deploy the broker handler (owner).
3. Upgrade the PROD host runtime (boto3) and install the runtime package and units.
4. Run the real custody ceremony for pins/registry/anchor/trust on PROD.
5. Stage -> install -> observe -> rollback -> closeout in the sandbox with the final candidate.
6. Rehearse rescue and RTO on PROD with SSM masked (short window).
7. Cutover with the pre-agreed stop conditions.

## 7. Stop conditions

Any of: missing anchor validity, mismatch of pins or registry, a failed checksum
on restore, an SSM unit that does not return to active/enabled, a rescue channel
that cannot be proven, or a required signature produced by the same act without
ratification.

## 8. Open owner decisions

1. Ratify the unipersonal deviations (`a12-unipersonal-deviations.md`) or name a
   second person.
2. Authorize the IAM delta and the broker handler deployment.
3. Authorize the PROD runtime upgrade and the custody ceremony date.

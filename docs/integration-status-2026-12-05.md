# Integration status and MVP blockers

**Snapshot:** 2026-12-05 22:51 UTC, after natural Foundation/BQI offline runs
completed for #178 head `bd6bacb` and current-head validation of #172, plus the
latest #180 exact-head BCI run.
`main` remains at the post-#173 baseline. Recheck GitHub before each
integration decision; this record is not authority to operate AWS, active QA,
production, DNS or commercial systems.

## Repository and branch protection

- `origin/main`: `88ab5db86eb335195b1c5f9c7aef50ca63dd49fc` (656 commits).
- GitHub lists 101 branches, including 12 `archive/pr-*` refs. All 23 source
  branches for closed, unmerged PRs were still present in the branch audit.
  No branch was deleted or pruned by this coordination.
- PR inventory: 180 total; 148 merged, 23 closed without merge, and nine open
  drafts (#169, #172, #174–#180). All nine open PRs were drafts at the latest
  observation; twenty closed/unmerged PRs were drafts when closed.
- `main` protection: strict updates; only required status `checks`; zero
  approvals required; admins included; conversations must be resolved;
  force-push and branch deletion disabled.
- GitHub Actions API reports 29 active workflows; the current `main` tree has
  25 workflow files. Four API-registered BCI paths
  (`bci-dependency-impact`, `bci-parallel-foundation`,
  `bci-release-security`, `bci-workflow-audit`) are not in the current tree;
  treat committed workflow files, not the API count, as executable sources.

## Integrated PRs

| PR | Result | Verification and scope |
|---|---|---|
| [#164](https://github.com/donardi-1997/bakata/pull/164) | **MERGED** `dd9e8c8b` | Required checks passed; merge is an ancestor of `main`. Post-merge Foundation run `47559411866` passed. BPR code/evidence only. |
| [#168](https://github.com/donardi-1997/bakata/pull/168) | **MERGED** `45dfbab7` | Final head `5b8a8ec`; required `checks` and parallel lanes passed in `47560073540` (218 s); serial-control jobs were skipped on this PR run. Separate same-SHA control evidence `47556839494` passed on earlier implementation SHA `ab5765d` (not the final PR SHA). Post-merge Foundation `47561378858` passed. No deployment job. |
| [#167](https://github.com/donardi-1997/bakata/pull/167) | **MERGED** `aa0e3381` | Foundation and BAO validations passed; post-merge Foundation run `47562145468` passed. Static/opt-in governance only; no live activation. |
| [#166](https://github.com/donardi-1997/bakata/pull/166) | **MERGED** `f74608fb` | Final head `3aeb186` passed required `checks`, BQI offline infrastructure, Lightsail, browser, recovery/catalog and disposable-runtime validations. Serial-control jobs were skipped because this was not a `bci control` run. Post-merge Foundation `47563689640` and BQI offline `47563689663` passed. Selected RC2/BQI material was merged with provenance; no live QA deployment. |
| [#146](https://github.com/donardi-1997/bakata/pull/146) | **MERGED** `fb05d4de` | Head `e48951d`; BTH workflow and required Foundation `checks` passed (`47563794957`, `47563794923`). Post-merge Foundation `47564204821` passed in 230 s. BTH is hosted-runner synthetic validation, not AWS/store deployment. The old checkout accessibility assertions were extracted to a shared helper and remain invoked by the standalone test; no test was removed. |
| [#157](https://github.com/donardi-1997/bakata/pull/157) | **MERGED** `55c594b0` | BIF implementation; merge is code only. |
| [#158](https://github.com/donardi-1997/bakata/pull/158) | **MERGED** `f559c6a6` | BBA implementation; recurring schedule remains disabled and commerce actions remain gated. |
| [#159](https://github.com/donardi-1997/bakata/pull/159) | **MERGED** `eaa01ca3` | BPR readiness implementation; no production adapter or promotion authorization. |
| [#170](https://github.com/donardi-1997/bakata/pull/170) | **MERGED** `42eafb28` | Head `a238f13`; Foundation `checks` and all parallel lanes passed in `47564984197` (208 s). Adds exact-commit consolidated overlay staging and tests; no workflow file, installer or live-service action. Post-merge Foundation `47565484676` passed in 220 s. |
| [#171](https://github.com/donardi-1997/bakata/pull/171) | **MERGED** `57310a34` | Head `7db3bef`; `checks`, all parallel Foundation lanes, BQI offline and Windows profile cleanup passed (`47565672291`, 212 s; `47565672345`, 56 s). Serial-control jobs were skipped. The offline-tested receipt parser adds no endpoint; existing recovery code now additionally requires the QA sandbox approval flag. No deploy workflow was added or invoked. Post-merge Foundation `47566194435` passed in 228 s. |
| [#173](https://github.com/donardi-1997/bakata/pull/173) | **MERGED** `88ab5db8` | Final head `680b232`; required `checks` and all six parallel Foundation lanes passed in `47566962581` (266 s). Serial-control jobs were skipped. Adds bounded seconds/milliseconds signature timestamp compatibility and a disposable cross-release switch rehearsal; no live QA deploy or payment. Post-merge Foundation `47567418474` passed in 218 s. |

The integration merges in this inventory were verified against remote `main`;
none was performed from this coordinator worktree. No merge here authorizes
changes to active QA, production, DNS, payments, products or supplier operations.

## Open delivery

- [#169 — BIF: exponer evidencia y prioridad en el panel](https://github.com/donardi-1997/bakata/pull/169) is **OPEN / DRAFT**, head
  `7051f9f`, based on `fb05d4d`; **BEHIND** current `main` `88ab5db`. Required
  `checks`, offline contracts, backup/restore, store runtime and browser lanes
  passed on that old head (`47564223342`); serial-control jobs were skipped.
  OC-5 must synchronize and rerun checks. It changes BIF projection/UI code and
  overlaps #174's audit/readiness documentation; preserve both scopes and
  reconcile the BIF→BBA evidence contract before integration. OC-3's explicit
  coordination request is unanswered; no observed-data schema or handoff is
  approved.
- [#172 — harden Mercado Pago sandbox policy and egress](https://github.com/donardi-1997/bakata/pull/172) is **OPEN / DRAFT**, current
  head `ae55016`, based on current `main` `88ab5db`; merge state **CLEAN**.
  Exact-head Foundation `47573864695` passed in 218 s; BQI Lightsail
  `47573864714` (53 s), BQI infrastructure `47573864654` (27 s), and recovery/
  catalog `47573864657` (103 s) also passed. Foundation `checks` and all six
  parallel lanes passed; serial-control was skipped. Previous code head
  `bd4afe3` had diagnosed source-pin failures (`qa_guard` manifest mismatch
  and consolidated-overlay hash mismatch) in `47573461446`/`47573461526`;
  later sync/pin commits are validated by the current green head.
  The code now requires explicit `checkbox_checkout_test_mode=yes`, the
  versioned policy approval, `_mp_access_token_test`, and exact bearer-bound
  allowlisted egress; it does not infer environment from `APP_USR`. The
  code-level selector/egress concern is addressed. Before any future sandbox
  use, the QA owner must still verify the real test-token source/provenance;
  fixture tests cannot establish that from the option name. Callback/relay and
  new E2E payment acceptance remain blocked/NO-GO. No active QA changes were
  performed.
- [#174 — BIF readiness and provider-bridge research intake](https://github.com/donardi-1997/bakata/pull/174) is **OPEN / DRAFT**, current
  head `08e4c15`, based on `88ab5db`. The code head `8321992` added bounded,
  read-only research intake from an existing `BridgeArchive`; it does not
  capture provider data or make BIF observed-mode/commercial recommendations.
  Foundation `47571101554` and BCI dispatch `47571114181` passed on that code
  head. The current documentation head has Foundation `47571760525` and BCI
  dispatch `47571774924` SUCCESS; serial-control jobs were skipped. OC1 found
  a provenance pairing defect: independent `MIN(page_sha)` and
  `MIN(approval_ref)` can combine values from different pages; see
  [review note](https://github.com/donardi-1997/bakata/pull/174#issuecomment-7445735013).
  Keep both scopes separate from #169; the author retitled and updated the
  description. Draft status and this unresolved review finding block integration.
- [#175 — BPR QA→production promotion gates](https://github.com/donardi-1997/bakata/pull/175) is **OPEN / DRAFT**, head
  `7b46bea`, based on `88ab5db`; merge state **CLEAN**, but draft status is
  respected. Foundation and required `checks` passed in `47567931358`
  (200 s); BQI offline validation passed in `47567931349` (36 s); its BCI
  dispatch `47567965932` also succeeded on the same SHA (226 s). It changes
  offline promotion contracts/tests and readiness/runbook docs that overlap
  this coordinator. No deployment occurred; retain the draft until its author
  declares it ready and independent review is complete. OC1 flagged that an
  unverified rollback retains the adapter lock but still deletes rollback
  artifacts; follow-up #180 addresses retention and the Windows cleanup finding
  with exact-head CI and a native Windows regression (see below and
  [latest follow-up](https://github.com/donardi-1997/bakata/pull/180#issuecomment-7446750758)).
- [#180 — BPR retain staging on ambiguous rollback](https://github.com/donardi-1997/bakata/pull/180) is **OPEN / DRAFT**, head
  `89e2bbe`, stacked on #175 head `7b46bea`. It retains read-only deploy and
  rollback artifacts and exposes a basename-only reconciliation reference
  when rollback fails or cannot be verified; ordinary staging cleanup retries
  owner-write only for paths within the stage and never chmods symlinks. The
  Windows `shutil.rmtree`/read-only (`0o400`) finding is addressed at the
  helper/test level: exact-head Windows/Python 3.10 targeted tests passed 2/2,
  including native read-only unlink; the Linux/Python 3.12 BPR suite reported
  23 passed and one Windows-only skip. Exact-head BCI Full CI `47576720780`
  passed in 236 s with `checks` and all six parallel lanes; serial-control was
  skipped. Previous head `2e79c57` also passed Full CI `47576097767` (228 s),
  but does not substitute for the exact current head. The broader transaction
  tests reject Windows as an unsupported execution platform; this evidence
  covers cleanup only, not a Windows promotion transaction. #180 remains
  draft and dependent on #175; neither can be integrated separately.
- [#176 — BLV-01 coordinated QA backup gate](https://github.com/donardi-1997/bakata/pull/176) is **OPEN / DRAFT**, head
  `5d0b151`, based on `88ab5db`; merge state **CLEAN**. Foundation and
  required `checks` passed in `47567945420` (216 s); serial-control jobs were
  skipped. Adds an offline gate requiring explicit capture authorization and
  externally quiesced writers; it does not stop/restart services or perform a
  backup. Active QA capture and isolated restore validation remain pending.
- [#177 — BBA autonomous runtime and QA handoff](https://github.com/donardi-1997/bakata/pull/177) is **OPEN / DRAFT**, current head
  `2072fec`, based on `88ab5db`. Code head `a44608a` passed Foundation
  `47571123372` (236 s), including required checks and all six parallel lanes;
  serial-control was skipped. That commit restores legacy `unknowns` limit 20
  and adds 5-item/21-item compatibility fixtures, resolving OC1's earlier
  concern. Current documentation-only Foundation `47571851437` passed in
  211 s; serial-control jobs were skipped. The preceding run `47570927521` was
  cancelled on supersession, not a test failure. A read-only import preflight
  found the operator profile account
  `765761474007` differs from the QA instance role account `022499043430`;
  it stopped before reading an S3 object. Import remains blocked pending an
  owner/operator-confirmed host/account/role mapping; no IAM change is
  requested. Automatic BIF→BBA observed-data handoff also remains unresolved.
  BBA schedule stays disabled.
- [#179 — BLV candidate-tree integrity for QA backup](https://github.com/donardi-1997/bakata/pull/179) is **OPEN / DRAFT**, head
  `693a5ac`, stacked on #176's head `5d0b151`. It adds a no-follow tree
  inventory and drift checks around archiving candidate contents. BCI dispatch
  `47571502372` passed all six parallel lanes and `checks` on the exact SHA
  (225 s); serial-control was skipped. This remains an offline gate change,
  not a real backup/restore. It depends on #176 and cannot be integrated alone.
- [#178 — OC1 coordinator inventory](https://github.com/donardi-1997/bakata/pull/178) is **OPEN / DRAFT**, head
  `bd6bacb`, based on `88ab5db`. Natural Foundation `47578884414` passed in
  213 s: required `checks` and all six parallel lanes passed; serial-control
  jobs were skipped. BQI offline run `47578884430` passed in 71 s. The prior
  head `a540e6c` also passed Foundation/BQI offline (`47578463110`, 210 s;
  `47578463037`, 71 s); earlier heads `625c37e`, `f5f2d9c`, `05d328a`,
  `972a3a3`, `db8af85`, `4341e9b`, `5d93fb9`, `e5b8ed1` and `39083d6` passed
  their natural runs as well. The PR is documentation-only, does not deploy,
  and overlaps agent-owned BQI/BIF/BPR/BBA documentation; resolve those
  overlaps before any future integration.
- Payments/BQI #166/#171/#173, BBA #158, BPR #159/#164/#170 and initial BIF
  #157 are integrated as code. Follow-ups #169, #172 and #174–#180 remain
  drafts. **No open PR is merged or declared integration-ready by this
  coordinator.**

## Closed without merge: preservation audit

All source branches remained available at audit time; do not cherry-pick or
reintroduce superseded variants without a file-level review.

- **#161:** final head `c57fa8c` is an ancestor of `main`; no replay needed.
- **#107–#113:** successors #114/#116 are merged. #109, #112 and #113 selected
  blobs match `main`; #107, #108, #110 and #111 have evolved/different blobs
  on limited paths. Their original refs remain available.
- **#123–#124:** later BCC work is present in merged successors #126 and
  #128–#130. Some files evolved; no duplicate cherry-pick.
- **#137–#138, #150–#152 and #156:** selected QA/BQI/RC2 code, tests, evidence
  and decisions were recovered by #166 with exact source refs and a blob
  manifest in [`release/rc2-bqi-recovery-2026-12-05.md`](release/rc2-bqi-recovery-2026-12-05.md).
  At `origin/main` `88ab5db`, the #156 payment acceptance document's Git blob
  (`81d8edb0d90ead5f3f77710ec5ccd3485aa9ac9c`) matches the archived source
  commit `8e1451b`; the pending coordinator edit adds current integration
  context. Earlier workflow and QA Guard variants remain inspectable; selected
  recovery is not proof every old variant is a superset.
- **#141, #144, #153–#155:** preserved by source refs and governance/recovery
  documentation; selected BAO material was integrated through #167, and
  checkout-accessibility logic was reused by #146. No execution authorization
  follows from that recovery.
- **#145 and #148:** older CI/CD proposals are superseded by current BCI and
  QA→production controls. Do not restore automatic Dev CD or historical roles.

The 23 closed/unmerged PRs were #107–113, #123–124, #137–138, #141, #144–145,
#148, #150–156 and #161. The source refs remain; no broad branch cleanup was
performed. Blob differences alone are not semantic equivalence.

## Natural CI timing and stability

Durations are elapsed from run creation to completion. Runs were not dispatched
for timing; one sample per SHA is not a flakiness or percentile estimate.

| Run | SHA / event | Result | Elapsed |
|---|---|---:|---:|
| [47556839494](https://github.com/donardi-1997/bakata/actions/runs/47556839494) | `ab5765d`, #168 earlier same-SHA serial control | success | 987 s total; serial lane 757 s |
| [47560073540](https://github.com/donardi-1997/bakata/actions/runs/47560073540) | `5b8a8ec`, #168 final PR Foundation | success; serial jobs skipped | 218 s |
| [47561378858](https://github.com/donardi-1997/bakata/actions/runs/47561378858) | `45dfbab`, main after #168 | success | 219 s |
| [47561504351](https://github.com/donardi-1997/bakata/actions/runs/47561504351) | `9b74f26`, #167 PR | success | 226 s |
| [47562145468](https://github.com/donardi-1997/bakata/actions/runs/47562145468) | `aa0e338`, main after #167 | success | 226 s |
| [47563082056](https://github.com/donardi-1997/bakata/actions/runs/47563082056) | `3aeb186`, #166 Foundation | success | 246 s |
| [47563082046](https://github.com/donardi-1997/bakata/actions/runs/47563082046) | `3aeb186`, #166 recovery/catalog | success | 111 s |
| [47563082033](https://github.com/donardi-1997/bakata/actions/runs/47563082033) | `3aeb186`, #166 Lightsail | success | 61 s |
| [47563082034](https://github.com/donardi-1997/bakata/actions/runs/47563082034) | `3aeb186`, #166 browser | success | 34 s |
| [47563082028](https://github.com/donardi-1997/bakata/actions/runs/47563082028) | `3aeb186`, #166 BQI infra | success | 33 s |
| [47563689640](https://github.com/donardi-1997/bakata/actions/runs/47563689640) | `f74608f`, main after #166 | success | 209 s |
| [47563689663](https://github.com/donardi-1997/bakata/actions/runs/47563689663) | `f74608f`, main BQI infra | success | 30 s |
| [47563794957](https://github.com/donardi-1997/bakata/actions/runs/47563794957) | `e48951d`, #146 BTH | success | 183 s |
| [47563794923](https://github.com/donardi-1997/bakata/actions/runs/47563794923) | `e48951d`, #146 Foundation | success | 223 s |
| [47564204821](https://github.com/donardi-1997/bakata/actions/runs/47564204821) | `fb05d4d`, main after #146 | success | 230 s |
| [47564984197](https://github.com/donardi-1997/bakata/actions/runs/47564984197) | `a238f13`, #170 Foundation | success | 208 s |
| [47565484676](https://github.com/donardi-1997/bakata/actions/runs/47565484676) | `42eafb2`, main after #170 | success | 220 s |
| [47564223342](https://github.com/donardi-1997/bakata/actions/runs/47564223342) | `7051f9f`, #169 Foundation | success | 204 s |
| [47565672291](https://github.com/donardi-1997/bakata/actions/runs/47565672291) | `7db3bef`, #171 Foundation | success | 212 s |
| [47565672345](https://github.com/donardi-1997/bakata/actions/runs/47565672345) | `7db3bef`, #171 Lightsail + Windows cleanup | success | 56 s |
| [47566194435](https://github.com/donardi-1997/bakata/actions/runs/47566194435) | `57310a3`, main after #171 | success | 228 s |
| [47566962581](https://github.com/donardi-1997/bakata/actions/runs/47566962581) | `680b232`, #173 PR Foundation | success; serial jobs skipped | 266 s |
| [47567418474](https://github.com/donardi-1997/bakata/actions/runs/47567418474) | `88ab5db`, main after #173 | success | 218 s |
| [47567931358](https://github.com/donardi-1997/bakata/actions/runs/47567931358) | `7b46bea`, #175 current PR Foundation | success; serial jobs skipped | 200 s |
| [47567931349](https://github.com/donardi-1997/bakata/actions/runs/47567931349) | `7b46bea`, #175 BQI offline | success | 36 s |
| [47567945420](https://github.com/donardi-1997/bakata/actions/runs/47567945420) | `5d0b151`, #176 PR Foundation | success; serial jobs skipped | 216 s |
| [47568324488](https://github.com/donardi-1997/bakata/actions/runs/47568324488) | `9a77e0e`, #174 earlier documentation PR Foundation | success; serial jobs skipped | 220 s |
| [47568239388](https://github.com/donardi-1997/bakata/actions/runs/47568239388) | `3e2e9d5`, #177 earlier PR Foundation | success; serial jobs skipped | 216 s |
| [47568864578](https://github.com/donardi-1997/bakata/actions/runs/47568864578) | `aaf23f5`, #177 earlier PR Foundation | success; serial jobs skipped | 210 s |
| [47569536303](https://github.com/donardi-1997/bakata/actions/runs/47569536303) | `b1f1df3`, #178 current PR Foundation | success; serial jobs skipped | 238 s |
| [47569536356](https://github.com/donardi-1997/bakata/actions/runs/47569536356) | `b1f1df3`, #178 BQI offline + Windows cleanup | success | 44 s |
| [47570951128](https://github.com/donardi-1997/bakata/actions/runs/47570951128) | `39083d6`, #178 Foundation | success; serial jobs skipped | 233 s |
| [47570951144](https://github.com/donardi-1997/bakata/actions/runs/47570951144) | `39083d6`, #178 BQI offline + Windows cleanup | success | 70 s |
| [47571101554](https://github.com/donardi-1997/bakata/actions/runs/47571101554) | `8321992`, #174 code-head Foundation | success; serial jobs skipped | 224 s |
| [47571114181](https://github.com/donardi-1997/bakata/actions/runs/47571114181) | `8321992`, #174 BCI dispatch | success; serial-control jobs skipped | 211 s |
| [47571123372](https://github.com/donardi-1997/bakata/actions/runs/47571123372) | `a44608a`, #177 code-head Foundation | success; serial jobs skipped | 236 s |
| [47571502372](https://github.com/donardi-1997/bakata/actions/runs/47571502372) | `693a5ac`, #179 BCI dispatch | success; serial-control jobs skipped | 225 s |
| [47571760525](https://github.com/donardi-1997/bakata/actions/runs/47571760525) | `08e4c15`, #174 current Foundation | success; serial jobs skipped | 224 s |
| [47571774924](https://github.com/donardi-1997/bakata/actions/runs/47571774924) | `08e4c15`, #174 current BCI dispatch | success; serial-control jobs skipped | 222 s |
| [47571851437](https://github.com/donardi-1997/bakata/actions/runs/47571851437) | `2072fec`, #177 current docs-head Foundation | success; serial jobs skipped | 211 s |
| [47572918079](https://github.com/donardi-1997/bakata/actions/runs/47572918079) | `e5b8ed1`, #178 current Foundation | success; `checks` + six parallel lanes; serial jobs skipped | 198 s |
| [47572918072](https://github.com/donardi-1997/bakata/actions/runs/47572918072) | `e5b8ed1`, #178 BQI offline + Windows cleanup | success | 76 s |
| [47572846455](https://github.com/donardi-1997/bakata/actions/runs/47572846455) | `1b48dcf`, #180 BCI Full CI dispatch | success; six parallel lanes + `checks`; serial skipped | 177 s |
| [47573394873](https://github.com/donardi-1997/bakata/actions/runs/47573394873) | `5d93fb9`, #178 current Foundation | success; `checks` + six parallel lanes; serial jobs skipped | 217 s |
| [47573394893](https://github.com/donardi-1997/bakata/actions/runs/47573394893) | `5d93fb9`, #178 BQI offline + Windows cleanup | success | 48 s |
| [47573461526](https://github.com/donardi-1997/bakata/actions/runs/47573461526) | `bd4afe3`, #172 Foundation | failure; stale BPR consolidated-overlay source hash | 186 s |
| [47573461446](https://github.com/donardi-1997/bakata/actions/runs/47573461446) | `bd4afe3`, #172 BQI Lightsail | failure; stale QA Guard manifest source hash | 50 s |
| [47573461543](https://github.com/donardi-1997/bakata/actions/runs/47573461543) | `bd4afe3`, #172 BQI infrastructure | success | 32 s |
| [47573461449](https://github.com/donardi-1997/bakata/actions/runs/47573461449) | `bd4afe3`, #172 recovery/catalog | success | 116 s |
| [47573864695](https://github.com/donardi-1997/bakata/actions/runs/47573864695) | `ae55016`, #172 current Foundation | success; `checks` + six parallel lanes; serial skipped | 218 s |
| [47573864714](https://github.com/donardi-1997/bakata/actions/runs/47573864714) | `ae55016`, #172 BQI Lightsail + Windows cleanup | success | 53 s |
| [47573864654](https://github.com/donardi-1997/bakata/actions/runs/47573864654) | `ae55016`, #172 BQI infrastructure | success | 27 s |
| [47573864657](https://github.com/donardi-1997/bakata/actions/runs/47573864657) | `ae55016`, #172 recovery/catalog | success | 103 s |
| [47573974410](https://github.com/donardi-1997/bakata/actions/runs/47573974410) | `4341e9b`, #178 current Foundation | success; `checks` + six parallel lanes; serial skipped | 213 s |
| [47573974463](https://github.com/donardi-1997/bakata/actions/runs/47573974463) | `4341e9b`, #178 BQI offline + Windows cleanup | success | 64 s |
| [47574851216](https://github.com/donardi-1997/bakata/actions/runs/47574851216) | `db8af85`, #178 current Foundation | success; `checks` + six parallel lanes; serial skipped | 223 s |
| [47574851228](https://github.com/donardi-1997/bakata/actions/runs/47574851228) | `db8af85`, #178 BQI offline + Windows cleanup | success | 79 s |
| [47575378673](https://github.com/donardi-1997/bakata/actions/runs/47575378673) | `972a3a3`, #178 current Foundation | success; `checks` + six parallel lanes; serial skipped | 212 s |
| [47575378661](https://github.com/donardi-1997/bakata/actions/runs/47575378661) | `972a3a3`, #178 BQI offline + Windows cleanup | success | 45 s |
| [47576097767](https://github.com/donardi-1997/bakata/actions/runs/47576097767) | `2e79c57`, #180 BCI Full CI dispatch | success; six parallel lanes + `checks`; serial skipped | 228 s |
| [47576152978](https://github.com/donardi-1997/bakata/actions/runs/47576152978) | `05d328a`, #178 current Foundation | success; `checks` + six parallel lanes; serial skipped | 223 s |
| [47576152916](https://github.com/donardi-1997/bakata/actions/runs/47576152916) | `05d328a`, #178 BQI offline + Windows cleanup | success | 63 s |
| [47576720780](https://github.com/donardi-1997/bakata/actions/runs/47576720780) | `89e2bbe`, #180 BCI Full CI dispatch | success; six parallel lanes + `checks`; serial skipped | 236 s |
| [47577529828](https://github.com/donardi-1997/bakata/actions/runs/47577529828) | `f5f2d9c`, #178 current Foundation | success; `checks` + six parallel lanes; serial skipped | 217 s |
| [47577529825](https://github.com/donardi-1997/bakata/actions/runs/47577529825) | `f5f2d9c`, #178 BQI offline + Windows cleanup | success | 50 s |
| [47578012732](https://github.com/donardi-1997/bakata/actions/runs/47578012732) | `625c37e`, #178 current Foundation | success; `checks` + six parallel lanes; serial skipped | 209 s |
| [47578012630](https://github.com/donardi-1997/bakata/actions/runs/47578012630) | `625c37e`, #178 BQI offline + Windows cleanup | success | 55 s |
| [47578463110](https://github.com/donardi-1997/bakata/actions/runs/47578463110) | `a540e6c`, #178 current Foundation | success; `checks` + six parallel lanes; serial skipped | 210 s |
| [47578463037](https://github.com/donardi-1997/bakata/actions/runs/47578463037) | `a540e6c`, #178 BQI offline + Windows cleanup | success | 71 s |
| [47578884414](https://github.com/donardi-1997/bakata/actions/runs/47578884414) | `bd6bacb`, #178 current Foundation | success; `checks` + six parallel lanes; serial skipped | 213 s |
| [47578884430](https://github.com/donardi-1997/bakata/actions/runs/47578884430) | `bd6bacb`, #178 BQI offline + Windows cleanup | success | 71 s |

`python scripts/bci.py fast` on local `fb05d4d` ran 76 BCI tests, dependency and
security inventories, the 69-step workflow/coverage check and design checks
successfully, then stopped because `node` was unavailable. This is an
incomplete local `fast`, not a pass; remote CI evidence above is separate.

On coordinator baseline `88ab5db`, `python scripts/bci.py fast` again passed
all 76 BCI unit tests, dependency/security inventories, the 69-step
workflow/coverage check and design checks, then stopped at
`node qa/header-css-test.mjs` because `node` is not installed on the Windows
host. The local run is incomplete, not green. `python scripts/bci.py
affected --plan-only` classified this documentation-only diff as
`offline_contracts`; `git diff --check` passed.

On this inventory refresh, `bci fast` again passed the 76 BCI tests, dependency
and security inventories, workflow coverage and design checks, then stopped
because `node` is unavailable for `qa/header-css-test.mjs`; it is incomplete,
not a local pass. `affected --plan-only` again classified documentation /
`offline_contracts` (its local static checks likewise stop at the missing
Node.js executable).
PR #172 is now synchronized to `main`; its current head `ae55016` passed
Foundation and all BQI/offline lanes, but remains draft with test-token
provenance and E2E authorization outstanding. PR #174's current head
(`08e4c15`) has successful Foundation and BCI dispatch; PR #177's code head
(`a44608a`) and newer documentation head (`2072fec`) passed Foundation. PR
#179's exact head passed BCI dispatch but is stacked on draft #176. PR #180's
current exact head `89e2bbe` passed BCI Full CI and targeted native Windows
cleanup tests; the read-only cleanup finding is addressed at code/test level,
but #180 remains draft and stacked on draft #175. All nine open PRs remain
drafts; no author has declared these PRs ready for integration. Coordinator
draft #178 passed natural Foundation/offline checks on `bd6bacb`; no serial
`bci control` run was dispatched. Earlier #178 heads `a540e6c`, `625c37e`,
`f5f2d9c`, `05d328a`, `972a3a3`, `db8af85`, `4341e9b`, `5d93fb9`, `e5b8ed1`
and `39083d6` also passed their natural runs; these are distinct SHA
validations, not redundant manual dispatches.

Earlier #166 head `a025bf8` failed the Lightsail manifest source-hash check
(`47562812018`, 67 s). The next head `3aeb186` corrected the candidate pin and
passed Lightsail in 61 s. This is a diagnosed failure/correction, not evidence
of statistical stability.

## MVP blockers and next actions

- **Payments/BQI:** #166/#171/#173 are code-integrated, but callback/relay authentication,
  concurrent idempotency and recovery, independent credential invalidation,
  operational backup/restore and complete checkout acceptance remain
  **NO-GO**. #171 adds an offline receipt boundary and sandbox-approval check;
  #173 adds timestamp compatibility and disposable cross-release evidence,
  but no callback endpoint or active backup. #172 is a synchronized draft
  candidate with explicit sandbox-mode/egress checks; its actual test-token
  provenance and new E2E remain unverified. CI does not authorize payment or
  active-QA operations.
- **BBA:** #158 is integrated; #177 remains draft despite its code-head CI
  success. Its report-import preflight stopped before S3 access because the QA
  instance account and fixed bucket account disagree. Owner confirmation,
  source coverage, cost reconciliation, commercial approval and human review
  remain gates. The recurring schedule is disabled; no product publication or
  agent-initiated commerce.
- **BPR:** #159/#164/#170 are integrated. #170 only stages a consolidated
  overlay from an immutable commit and reports deployment/active rollback as
  false. Promotion remains blocked without an approved production destination,
  adapter, signed provenance and separate human approvals. #175/#176/#180 have
  promising offline checks but remain drafts; #180's Windows read-only staging
  cleanup defect is addressed in code/tests, but no active promotion or durable
  lease is proven. #179 remains stacked on #176. Live capture/promotion has not
  occurred.
- **BIF:** #157 is integrated, but inputs remain synthetic. PR #169 remains
  draft and behind `main`; #174's bridge reader is a research intake, not BIF
  observed-mode integration. Its page digest/approval pairing needs correction.
  Authorized source, freshness/cost review, catalog approval, a versioned
  BIF→BBA contract and human decision are still required before commercial
  action.
- **Commercial/legal:** real orders, charges, dispatches, ads, email and product
  publication are not authorized. Legal, price, taxes, return and privacy
  decisions remain outside CI.

Only QA and production are target environments. `main` is validation-only;
QA workflows are manual. This coordination made no changes to AWS, DNS,
production or active QA services and did not modify another agent's branch or
worktree.

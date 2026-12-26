# Integration status and MVP blockers

> **Histórico.** Foto de esa fecha. Producción vigente: [production.md](production.md).

> Historical inventory captured on 2026-12-05. It is superseded by the
> 2026-12-06 GitHub state and `docs/autonomous-mvp-progress-2026-12-06.md`;
> do not use the PR counts or `main` SHA below as current state.

**Refreshed:** 2026-12-05, after the current GitHub inventory checks, local
#178 documentation merge and publication of draft integration PR #181. The
authoritative `main` baseline remains the
post-#173 commit
`88ab5db86eb335195b1c5f9c7aef50ca63dd49fc`; the separate
`integration/mvp-rc3` candidate branch contains the checkpoints recorded below.
Recheck GitHub before each integration decision. This inventory is not
authority to operate AWS, active QA, production, DNS or commercial systems.

## Repository and branch protection

- `origin/main`: `88ab5db86eb335195b1c5f9c7aef50ca63dd49fc` (656 commits).
- GitHub lists 102 branches, including 12 `archive/pr-*` refs. All 23 source
  branches for closed, unmerged PRs were still present in the branch audit.
  No branch was deleted or pruned by this coordination.
- PR inventory: 181 total; 148 merged, 23 closed without merge, and ten open
  drafts (#169, #172, #174–#181). Nine are source PRs; #181 is the separate
  combined integration candidate. Twenty closed/unmerged PRs were drafts when
  closed.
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
| [#164](https://github.com/donardi-1997/bakata/pull/164) | **MERGED** `dd9e8c8b1a11b5df2ad3df454e480f4cc8250a1f` | Required checks passed; merge is an ancestor of `origin/main`. Post-merge Foundation run `47559411866` passed. BPR code/evidence only. |
| [#168](https://github.com/donardi-1997/bakata/pull/168) | **MERGED** `45dfbab7d93f566f09dc72ff111665e220e97956` | Final head `5b8a8ec98365a1be9352d09a947d46ddafb1dc13`; required `checks` and parallel lanes passed in `47560073540` (218 s); serial-control jobs were skipped on this PR run. Separate same-SHA control evidence `47556839494` passed on earlier implementation SHA `ab5765d` (not the final PR SHA). Post-merge Foundation `47561378858` passed. No deployment job. |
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

## Open PRs and local integration candidate

GitHub currently reports ten open PRs: nine source PRs and integration PR #181;
all ten remain **DRAFT**. The source heads, base refs and checks were refreshed
without changing any source PR or branch. Draft status is respected; candidate
checkpoints below are not source-PR merges.

| PR | Current head / base | Exact-head checks and state |
|---|---|---|
| [#169 — BIF evidence panel](https://github.com/donardi-1997/bakata/pull/169) | `7051f9f`; base `fb05d4d`; **BEHIND** `main` `88ab5db` | `47564223342` passed Foundation and parallel lanes at that older base. Draft remains unsynchronized. Exact source head is present locally at checkpoint `4cb27a7`; combined Linux CI remains required. |
| [#172 — Mercado Pago sandbox policy/egress](https://github.com/donardi-1997/bakata/pull/172) | `ce6a2a8`; base `88ab5db`; **CLEAN** | Current Foundation `47581102981`, BQI infrastructure `47581102938`, Lightsail `47581102930`, and recovery/catalog `47581103012` all passed; `checks` and all six parallel lanes passed, serial-control skipped. The refreshed source head is in local checkpoint `09e0044`, not merged on GitHub. |
| [#174 — BIF bridge intake](https://github.com/donardi-1997/bakata/pull/174) | `e1fb202`; base `88ab5db`; **CLEAN** | Current Foundation `47575713409` and BCI dispatch `47575718769` passed. Exact source head is in local checkpoint `9dff668`; intake is bounded/read-only and does not authorize observed-mode commerce. The reported provenance-pairing defect is fixed only on the local candidate by `92cec92` with a regression test; the source PR remains unchanged and draft. |
| [#175 — BPR promotion gates](https://github.com/donardi-1997/bakata/pull/175) | `7b46bea`; base `88ab5db`; **CLEAN** | Foundation `47567931358`, BQI offline `47567931349`, and BCI dispatch `47567965932` passed. Local candidate checkpoint `914f64d`; offline contracts only, no active deployment. |
| [#176 — coordinated QA backup gate](https://github.com/donardi-1997/bakata/pull/176) | `5d0b151`; base `88ab5db`; **CLEAN** | Foundation `47567945420` passed. Local candidate checkpoint `02ce7a6`; authorization/quiescence gates are offline and no active backup was taken. |
| [#177 — BBA autonomous runtime and QA handoff](https://github.com/donardi-1997/bakata/pull/177) | `37eecb0`; base `88ab5db`; **CLEAN** | Current Foundation `47581201898` passed `checks` and all six parallel lanes; BCI dispatch `47581210270` passed. Local checkpoint `473320c` includes the exact head. The read-only S3 import preflight stopped before object access due account/role mismatch; no IAM change was requested, and the recurring schedule remains disabled. |
| [#178 — coordinator inventory](https://github.com/donardi-1997/bakata/pull/178) | `b11de62`; base `88ab5db`; **CLEAN** | Current Foundation `47579409541` passed `checks` and all six parallel lanes; BQI Lightsail offline run `47579409549` passed. Documentation-only. It is the final source checkpoint in this local candidate; the source PR remains draft and unchanged. |
| [#179 — QA backup candidate-tree integrity](https://github.com/donardi-1997/bakata/pull/179) | `693a5ac`; based on #176 `5d0b151` | Exact-head BCI dispatch `47571502372` passed. Local candidate checkpoint `72d1937`; no backup/restore operation occurred. Stacked on #176. |
| [#180 — retain BPR staging after ambiguous rollback](https://github.com/donardi-1997/bakata/pull/180) | `89e2bbe`; based on #175 `7b46bea` | Exact-head BCI Full CI `47576720780` passed; native Windows cleanup tests passed 2/2 and Linux BPR suite reported 23 passed/one Windows-only skip. Local candidate checkpoint `c4fe051`; not a Windows promotion transaction or live rollback. Stacked on #175. |
| [#181 — combined MVP RC3 candidate](https://github.com/donardi-1997/bakata/pull/181) | Separate `integration/mvp-rc3` branch; base `main` `88ab5db`; **DRAFT** | Initial PR head `638bf08`; the live head and exact-SHA checks are tracked by GitHub on this PR. Combined-candidate CI is a merge gate; this draft authorizes no deployment or source-PR merge. |

### Candidate checkpoints

The local `integration/mvp-rc3` branch is based on `origin/main` `88ab5db`.
It contains local-only merge checkpoints for #176, #179, #172, #175, #180,
#169, #174 and #177, followed by refreshed #172 (`09e0044`). Coordinator
regression fix `92cec92` pairs each selected supplier-page digest with that
same page's approval reference. #178 is the final documentation checkpoint
(`7400a7c997c50e46510e7960bc28fa60697c945a`, parents `92cec92` and
`b11de62`). No source PR was marked ready, merged, closed, force-pushed or
edited by this work.

The exact candidate head, Full CI result and review state are tracked on draft
PR #181. Any future merge requires successful Full CI on the exact published
candidate SHA and closure of required review/operational gates. No source draft
is authorized to merge by this inventory.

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
  commit `8e1451b`; this candidate adds current integration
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
| [47575713409](https://github.com/donardi-1997/bakata/actions/runs/47575713409) | `e1fb202`, #174 current Foundation | success; serial-control skipped | 227 s |
| [47575718769](https://github.com/donardi-1997/bakata/actions/runs/47575718769) | `e1fb202`, #174 BCI dispatch | success; serial-control skipped | 223 s |
| [47579409541](https://github.com/donardi-1997/bakata/actions/runs/47579409541) | `b11de62`, #178 current Foundation | success; `checks` + six parallel lanes; serial jobs skipped | 186 s |
| [47579409549](https://github.com/donardi-1997/bakata/actions/runs/47579409549) | `b11de62`, #178 BQI Lightsail offline | success | 55 s |
| [47581102981](https://github.com/donardi-1997/bakata/actions/runs/47581102981) | `ce6a2a8`, #172 current Foundation | success; `checks` + six parallel lanes; serial jobs skipped | 213 s |
| [47581102938](https://github.com/donardi-1997/bakata/actions/runs/47581102938) | `ce6a2a8`, #172 BQI infrastructure | success | 27 s |
| [47581102930](https://github.com/donardi-1997/bakata/actions/runs/47581102930) | `ce6a2a8`, #172 BQI Lightsail | success | 62 s |
| [47581103012](https://github.com/donardi-1997/bakata/actions/runs/47581103012) | `ce6a2a8`, #172 recovery/catalog | success | 109 s |
| [47581201898](https://github.com/donardi-1997/bakata/actions/runs/47581201898) | `37eecb0`, #177 current Foundation | success; `checks` + six parallel lanes; serial jobs skipped | 230 s |
| [47581210270](https://github.com/donardi-1997/bakata/actions/runs/47581210270) | `37eecb0`, #177 BCI dispatch | success; serial-control skipped | 208 s |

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

On the initial combined-candidate PR head `638bf08`, the local `bci.py fast`
run passed all 76 BCI unit tests, dependency/security inventories, the 71-step
workflow/coverage check and design checks, then stopped at
`node qa/header-css-test.mjs` because Node is unavailable on this Windows host.
This candidate `fast` run is incomplete, not green. Its
`python scripts/bci.py affected --plan-only` result conservatively selected
Full CI (`shared_ci_security_or_infrastructure`): all six lanes
(`offline_contracts`, `backup_restore`, `store_runtime`, `browser_admin`,
`browser_catalog`, `browser_commerce`). Plan-only was advisory and did not
dispatch CI; successful exact-SHA Full CI remains required.

On this Windows worktree, BBA runtime tests passed 38/38 runnable cases with two
Linux-only file-lock tests skipped; `test_market_dropi.py` passed 6/6, including
the provenance-pairing regression. The full `test_bif*.py` discovery is blocked
at import by missing POSIX `fcntl`; PHP is unavailable. The BPR promotion
transaction suite deliberately rejects Windows private staging, so its local
run is not a transaction result. Linux CI remains required.

The latest exact-head runs above are natural PR/agent validations; no serial
`bci control` run was dispatched to collect timing data. Earlier #178 heads
listed in the table are distinct SHA validations, not redundant coordinator
dispatches. PR #181 is the live record for combined-candidate exact-head CI;
no suites were run solely to collect timing data.
Earlier #166 head `a025bf8` failed the Lightsail manifest source-hash check
(`47562812018`, 67 s). The next head `3aeb186` corrected the candidate pin and
passed Lightsail in 61 s. This is a diagnosed failure/correction, not evidence
of statistical stability.

## MVP blockers and next actions

- **Payments/BQI:** #166/#171/#173 are integrated as code; callback/relay
authentication, concurrent idempotency/recovery, independent credential
invalidation, operational backup/restore and complete checkout acceptance
remain **NO-GO**. Draft #172's sandbox egress and explicit, default-off refund
gates pass exact-head offline CI, but real test-token provenance remains
unverified. No payment/refund, provider call or active-QA change was made.
- **BBA:** #158 is integrated; draft #177 passes exact-head CI and is represented
locally. Its import preflight stopped before S3 access because the operator
profile and QA instance role resolve to different accounts. Owner confirmation,
source coverage, cost reconciliation, commercial approval and human review
remain gates. The recurring schedule stays disabled.
- **BPR/BLV:** #159/#164/#170 are integrated as code. Draft #175/#180 and
#176/#179 have exact-head offline checks; #180 cleanup tests do not establish
a Windows promotion transaction, and #179/#176 do not perform a live backup.
Promotion, active backup/restore, signed artifact provenance, destination
approval and separate human gates remain blocked. The local Windows
`test_bpr_promotion.py` run is not a transaction result: the transaction cases
stop at the intentional `private-staging-platform-unsupported` guard, and the
shell deployment-script check cannot execute natively. Exact #180 Linux BPR
coverage reported 23 passed and one Windows-only skip; combined-candidate Linux
Full CI remains required.
- **BIF:** #157 is integrated as code; inputs remain synthetic. #169 is still a
draft behind `main`; #174's exact source head is in the local candidate but
remains a draft. Candidate commit `92cec92` fixes the reported page
digest/approval pairing and adds regression coverage; the source PR was not
edited. Authorized data, freshness/cost review, catalog approval, and human
decision remain required before commercial action.
- **Commercial/legal:** real orders, charges, dispatches, ads, email and product
  publication are not authorized. Legal, price, taxes, return and privacy
  decisions remain outside CI.

Only QA and production are target environments. `main` is validation-only;
QA workflows are manual. This coordination made no changes to AWS, DNS,
production or active QA services and did not modify another agent's branch or
worktree.

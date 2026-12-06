# BBA acceptance matrix

Snapshot: 2026-12-05. Statuses are `PASS`, `FAIL` or `BLOCKED`; synthetic
acceptance is not evidence of a real product, supplier, market or customer
source.

The BBA change reuses the BIF adapter from PR #157, merged into `main`
(`55c594b`). PR #158 merged into `main` as `f559c6a` at
`2026-12-05T16:56:03Z`; BPR PR #159 later merged as `eaa01ca` at
`2026-12-05T17:16:16Z`. These are repository merges, not production deployments
or commercial authorization. PR #156 remains an independent payment-QA change
and is not modified or treated as a BBA dependency.

At the latest branch audit, `origin/main` was fast-forwarded through `88ab5db`;
the intervening BLV changes had no BBA runtime paths. OC-5's PRs #169 (BIF
projection/panel) and #174 (MVP readiness documentation) remain open; their
current diffs do not change the BIF→BBA input adapter. BBA continues to consume
the merged PR #157 contract. Re-run the cross-contract check if OC-5 changes
the adapter/field contract or either PR adds such a change. A compatibility
note was posted to OC-5's PR #174 discussion
(`issuecomment-7445187711`) requesting coordinated review before any such change.

| Acceptance criterion | Status | Evidence / remaining limit |
|---|---|---|
| Approved model access and real inference | **PASS — prior runs; one additional partial run** | AWS Bedrock Converse used only GPT-OSS 120B, GPT-OSS 20B and Nova 2 Lite; prior run evidence is recorded in `docs/evidence/bba-live-acceptance-12-agents-2026-12-05.json` and `docs/evidence/bba-scheduled-acceptance-2026-12-05.json`. The deployed Lambda role's IAM simulation allowed `bedrock:InvokeModel` for each configured model/profile ARN, and Bedrock reported all three models `AVAILABLE`/`AUTHORIZED`. A later manual synthetic run used 26 requests and ended partial; see `docs/evidence/bba-qa-controlled-run-2026-12-05.json`. |
| Twelve roles and selected routing | **PASS historically; latest controlled run PARTIAL** | Prior full runs completed all 12 roles. In the latest recorded manual run, 11 roles completed and `inventory` blocked on `bedrock-ValidationException`; no automatic commercial action was enabled. |
| Bounded final-report contract across approved models | **PASS — probe** | GPT-OSS 120B/20B accepted Bedrock strict report-tool schemas; Nova 2 Lite rejected provider strict mode and passed the equivalent locally validated tool contract. Three real single-agent adapter runs and request/token counts are in `docs/evidence/bba-report-tool-live-probes-2026-12-05.json`; they used only the synthetic fixture and did not persist or mutate commerce. |
| Collaboration and bounded tool use | **PASS** | Shared read-only tools/reports let later roles and Director consume prior context; per role the runtime permits at most 2 read-only evidence calls plus one terminal report call within 3 turns. |
| Persistent memory and result evidence | **PASS historically; latest controlled run PARTIAL** | Prior run evidence records 12 DynamoDB checkpoints. The latest manual run saved its versioned S3 result and 11 checkpoints; `inventory` has no checkpoint and run/global locks ended `partial`. Exact hashes/versions are in `docs/evidence/bba-qa-controlled-run-2026-12-05.json`. |
| Persistent-store recovery safeguards | **PASS** | DynamoDB PITR is `ENABLED`; QA memory-table deletion protection was enabled by a reviewed CloudFormation update that changed only `BbaMemoryTable.DeletionProtectionEnabled`. See `docs/evidence/bba-infrastructure-protection-2026-12-05.json`. |
| Real BIF adapter path with fixture | **PASS** | Linux run passed 25/25 BBA tests including both BIF adapter integration cases; BIF fixture generator produced a normalized synthetic input. See `docs/evidence/bba-linux-fixture-tests-2026-12-05.json` and `docs/evidence/bba-bif-linux-fixture-2026-12-05.json`. |
| Bounded retry/fallback and checkpoint recovery implementation | **PASS — local deterministic tests** | The current branch tests explicit throttling retry, allowlisted fallback, no retry/fallback on ambiguous timeout, duplicate schedule claims, same-digest resume, checkpoint reuse, uncertain in-flight agent blocking and a three-attempt ceiling. `python services/bba/tests/test_bba_runtime.py`: 38 passed, 2 Linux-only BIF integration tests skipped in this Windows environment. Not deployed or proven against a live interrupted AWS invocation. |
| Evidence-separated report contract | **PASS — Python and local PHP-container tests** | Current runtime requires cited `facts` and cited `hypotheses` separately from `missing_data`; evidence aliases are normalized to SHA-256 before persistence. Dashboard preserves legacy `unknowns` up to the prior limit of 20 while the new `missing_data` contract remains bounded to 4; PHP fixtures accept five legacy unknowns and reject 21. BBA runtime tests pass. `php:8.3-cli` container passed Dashboard PHP lint and `scripts/test-bba-dashboard.php`; PHP is not installed on the Windows host. Full CI remains required before merge. |
| Version-pinned S3 → QA dashboard import path | **BLOCKED — importer candidate is unmerged; exact-version S3 grant not deployed** | Read-only SSM confirmed `boto3 1.34.46` under root and STS identity `BakataQaSSMRole` in account `765761474007`; simulation of the attached role for the selected completed synthetic run and exact `s3:VersionId` remains `implicitDeny`. A separate `PolicyInputList` simulation of the candidate policy returned `allowed` for the exact key/version and `implicitDeny` for a different version; it was not attached. PR #203 proposes the boto3 importer and a separately deployable CloudFormation policy scoped to one exact object key and one version; neither is deployed. The selected report `bba-synthetic-full-v3-20261205T053000Z` completed 12/12 agents with `commercial_authorized=false`, `execution_enabled=false`, and no actions taken. No S3 HEAD/GET/body read, import, IAM change or QA mutation occurred. Do not alter the identity guard or infer S3 access from IMDS. See `docs/evidence/bba-qa-boto3-root-preflight-2026-12-06.json`, `docs/evidence/bba-qa-identity-investigation-2026-12-05.json` and `docs/evidence/bba-live-acceptance-12-agents-2026-12-05.json`. |
| Automatic BIF → BBA ingestion | **BLOCKED — no observed BIF publisher or agreed observed-data contract** | The current adapter accepts only synthetic `bakata-bif-filter-v1` pages (`provider_queries=0`, `commercial_authorized=false`, `coverage_verified=false`); the BBA Lambda consumes an explicitly supplied `input_ref` from S3. No BIF-to-BBA S3/event publisher is implemented, and the requested observed products/costs/demand/competition/scoring/evidence-quality contract is not agreed. Coordination request posted to OC-5 on PR #169 (`issuecomment-7445526351`). Do not substitute a new manual JSON handoff or claim commercial usefulness from synthetic fixtures. |
| Controlled Bedrock QA run, cumulative inference ceiling USD 10 | **BLOCKED — authorized one-off returned PARTIAL; no rerun** | The prior user instruction authorized one synthetic manual test after identity validation, with a USD 10 budget ceiling and bounded calls/tokens/retries; this was that single test, not Scheduler delivery. Step Functions returned `SUCCEEDED`, but BBA returned `partial`: 11/12 agents, 26 requests, 74,766 input and 2,671 output tokens, 21 tool calls; `inventory` had `bedrock-ValidationException`, `usage_uncertain=true`, and no checkpoint. Do not retry the uncertain call; no further run is authorized. The modeled USD `3.663785` envelope is not a billing hard limit; exact charge is unknown and Cost Explorer's USD `0.16387021` is account/service-wide for 2026-12-05, not attributable to this run. The deployed Lambda package hash differs from the current worktree package, so this does not accept the PR runtime. Schedule remained `DISABLED`; zero executions remained running afterward. See `docs/evidence/bba-qa-controlled-run-2026-12-05.json`. |
| CI validation of this branch | **PASS — Foundation CI for SHA `254ffb8`** | Foundation run `47576549824` passed all six required lanes (`offline_contracts`, `backup_restore`, `store_runtime`, `browser_admin`, `browser_catalog`, `browser_commerce`) and the `checks` gate. `bci fast` passed 76 Python tests and static checks but remained incomplete because native Windows `node.exe` is absent; equivalent Node 24 tests and Compose checks passed separately. This evidence/matrix update requires CI for its new SHA; Full CI remains the integration gate. |
| EventBridge scheduling and cleanup | **PASS — bounded one-time / daily DISABLED (latest check 22:45Z)** | One-time schedules `055700Z`, `080000Z`, `083000Z` and `090000Z` dispatched with zero retries and auto-deleted; the 09:00 invocation count is 1. Read-only checks after the latest manual run confirmed `bakata-bba-qa-daily` remains `DISABLED` and there are zero running Step Functions executions. The latest execution was a manual start, not automatic Scheduler delivery. The schedule must remain disabled until automatic delivery, persistence/recovery, alerting and source gates pass. Its prior enabled interval had no verified automatic delivery. Scheduler trust remains limited to this schedule/account; target-error alarm was `OK`, dropped-invocation alarm `INSUFFICIENT_DATA`. See the prior live checkpoints and `docs/evidence/bba-qa-controlled-run-2026-12-05.json`. |
| One-time scheduled / post-hardening runtime | **PASS — distinct trigger evidence; recurring schedule BLOCKED** | The `schedule-20261205T090000Z` one-time schedule dispatch completed 12/12 with 12 DynamoDB checkpoints and exact fixture key/version/SHA match. The post-hardening 13:23 execution was a manual Step Functions start, not a Scheduler delivery. The recurring schedule's enabled interval has no verified automatic-delivery evidence and is now disabled. Earlier 05:57/08:00/08:30 one-time runs remain documented as partial. See `docs/evidence/bba-scheduled-acceptance-2026-12-05.json`, `docs/evidence/bba-post-hardening-runtime-acceptance-2026-12-05.json` and `docs/evidence/bba-schedule-gates-disabled-2026-12-05.json`. |
| Post-hardening runtime deployment and 12-agent smoke | **PASS — manual runtime smoke** | Change Set `bba-qa-daily-schedule-hardening-v2-20261205T130800Z` finished `UPDATE_COMPLETE` with artifact SHA `aaa24986…`, exact pinned S3 version and no replacements. A single manual Step Functions start using the scheduled payload completed 12/12, persisted 12 checkpoints and 29 real Bedrock requests; this is not misrepresented as an automatic Scheduler delivery. Full sanitized evidence, IAM/concurrency checks and token totals are in `docs/evidence/bba-post-hardening-runtime-acceptance-2026-12-05.json`. |
| WooCommerce QA integration | **PASS — read-only checkpoint** | The 05:30 and 09:00 reports plus the post-hardening 13:23 synthetic runtime report are imported with review `pending`; none is approved. Wrapper postflight shows `history_count=3`, `pending_report_count=3`, six review controls and 3 products from read-only WooCommerce CRUD; no IDs were stored or commerce writes made. A fresh read-only runtime check confirmed MariaDB `SELECT 1`, WordPress `7.1.5`, WooCommerce `11.3.1` and Bakatá Core active, with 68 tables; it did not query orders. Unauthenticated HTTPS still returns `401` with a Basic Auth challenge. QA PHP CLI is `8.3.37`; database container health is `healthy`. Backup `bba-qa-20261205T131253Z-5fb9f7d3cceb` preserved the QA candidate commit and its nine pre-existing dirty entries. This does not validate authenticated checkout, relay, worker or callback E2E. |
| Human approval boundary | **PASS** | Imported review is `pending`; all reports require human approval; `actions_taken=[]`, `execution_enabled=false`, and `commercial_authorized=false`. Review records do not execute commerce actions. |
| Synthetic 12-agent business cycle | **PASS** | BIF fixture → deterministic economics/CAC ceiling → agent recommendations → QA review panel. Input is explicitly synthetic; provider queries are zero and coverage is unverified. |
| Real commercial recommendation/cycle | **BLOCKED** | No authorized current catalog, product, supplier, market, fulfillment, customer-policy or demand source was verified. No products were published, prices changed, ads started, commercial email sent, orders created/charged, or dispatches made. |
| Monetary cost reconciliation | **BLOCKED — account/service total only** | Cost Explorer returned USD `0.16387021` unblended for Amazon Bedrock on 2026-12-05, account-wide. It is not attributed to BBA/model/run and may lag; no per-run charge evidence exists. The controlled run's `cost_usd` remains `null`; its modeled token-price envelope is indicative, not a hard billing cap. |
| Production deployment or commercial activation | **BLOCKED** | No production, Dev or DNS changes. PR #158's merge is repository integration only and did not deploy this branch or authorize commerce. The schedule remains disabled pending its operational gates. |
| Commit / draft PR handoff | **PASS — draft handoff created** | The user authorized `Adrian Felipe Guerra <adrianguerra9703@gmail.com>`; the identity is configured locally in this worktree only. Implementation and documentation commits are pushed on `feat/bba-autonomous-readiness-2026-12-05`; the single draft PR is [#177](https://github.com/donardi-1997/bakata/pull/177). No merge is authorized. |

## AWS live-run usage

Full run `bba-synthetic-full-v3-20261205T053000Z`: 29 Converse requests, 17
tool calls, 70,888 input tokens and 5,480 output tokens (76,368 total).
Scheduled attempts `055700Z`, `080000Z`, `083000Z` and `090000Z` used
respectively 26/14/72,705, 25/18/71,137, 28/21/79,763 and
25/23/73,064 requests/tool calls/total tokens.
The three-model report-tool probes used 10 requests, 10 tool calls and 16,185
tokens. The post-hardening runtime smoke used 29 requests, 23 tool calls,
82,356 input tokens and 2,870 output tokens (85,226 total). These documented
executions total 198 requests, 147 tool calls and 551,885 tokens; this includes
the ambiguous 08:30 attempt, the post-hardening smoke and the additional
controlled partial run (26 requests, 21 tools, 74,766 input and 2,671 output
tokens). Money cost remains `null` because no account/model billing evidence is
available; do not infer a per-token charge.
The recurring schedule is disabled pending automated-delivery and operational
gates. Its earlier enabled period did not produce verifiable automatic-delivery
evidence; manual and one-time runs are not counted as such.

## Addendum — post-merge status (2026-12-06)

- PR #203 is merged as `65534a26664b7fbbbbd192bb554d0c7052464206`.
  Full CI `47638255038` passed for the exact reviewed head `7bd0234`; the
  post-merge `Foundation checks` also passed for `65534a2`. The boto3 importer
  and exact-version IAM template are now in `main`, but neither is deployed.
  Read-only SSM `16b0b9f4-db9a-460c-9c73-ff9cbda7b80a` found the old wrapper
  still installed (SHA-256
  `fca67b1c06cffed885b7c657df6192ee35d1d830f7b9bdc62424f8e8ae1e4d83`),
  the candidate wrapper path absent or a symlink, and nine local entries in the
  QA candidate checkout. The selected 12/12 synthetic report is already
  imported with pending human review; it must not be reimported as commercial
  evidence. The exact S3 grant remains absent; no S3 read or QA mutation occurred.
- PRs #169 and #174 merged as `4cb27a7` and `9dff668`. Owner comments
  [#174 contract decision](https://github.com/donardi-1997/bakata/pull/174#issuecomment-7447777118)
  and [#177 consumer commitment](https://github.com/donardi-1997/bakata/pull/177#issuecomment-7447783336)
  define/assume `bakata-bif-observed-page-v1`, but do not establish that the
  OC-5 producer exists, an authorized writer is available, or that source/page/
  batch digests and receipt links are verified. The current adapter and Lambda
  remain synthetic-only; no observed artifact was captured or delivered.
- PR #177 remains OPEN/DRAFT/DIRTY with no checks for its current head
  `c0508ae`. Full CI `47587858737` is scoped to `f8ffa18`, not the current head.
  The local offline validator candidate `92395f3` is a separate partial line:
  56 BBA tests passed (2 Linux-only skips), but it is not integrated and has no
  Full CI. It validates digest formats and page-local limits only; it does not
  authenticate receipts, bind digests to source bytes, pin an S3 version or
  prove cross-page continuity. Do not open it as a parallel source contract or
  treat it as the #177 consumer.
- The synthetic-only `run_agents` guard was integrated in PR #205 as
  `be44d6b`. Its test rejects non-synthetic context before model/tool setup;
  post-merge Foundation checks `47643188439` passed for that main SHA. This
  protects the current orchestrator path but does not authenticate a future
  observed-data producer or make an observed Lambda handler side-effect-free.
- Current read-only AWS state check found the daily schedule `DISABLED` and
  zero running Step Functions executions. No schedule, IAM or runtime changes
  were made in this review.

## QA dashboard deployment

The BBA-only wrapper deployed plugin archive SHA-256
`319b452bb8694522a94d3eba4c8249fef9cb284f72c8129751e239290b5256b2` and
imported the validated AWS result into QA. Backup
`bba-qa-20261205T054857Z-319b452bb869` is private and scoped to BBA plugin,
activation and options state; it is not a customer-database dump. The dirty QA
candidate remained at `6f4768dbb7b7136e374341c9caf03c71d11a57f8` with its nine
pre-existing entries preserved. Full postflight details:
`docs/evidence/bba-qa-dashboard-integration-2026-12-05.json`.

The 09:00 run was imported after CI passed the dashboard tool-call-bound fix.
The three-file plugin archive SHA-256 is
`043b4e2b0f4390348e2acf315b06aaaa846e4a35d1fbac7f05f2fdb754d3dfc3`;
backup `bba-qa-20261205T092417Z-043b4e2b0f43` is private, and its report SHA
matches the exact versioned S3 result. Postflight preserved the same dirty QA
candidate, left review `pending`, rendered the dashboard for an authorized user,
and made only a read-only WooCommerce sample query. See
`docs/evidence/bba-scheduled-acceptance-2026-12-05.json`.

## Addendum — read-only preflight (2026-12-06)

- Foundation checks run `47629075009` passed for `main` SHA
  `3a0289c13fb7f814a66f030be7b1f4bf488e953c`. This is evidence for that
  `main` commit only; it does not validate this addendum, new changes, or PR
  #177. PR #177 remains draft and dirty, with no checks on its current head;
  do not integrate it.
- Separately, PR #201 remains draft and **BEHIND**. Its `Foundation checks`
  PR run `47629271354` succeeded for exact head SHA
  `95f5397b15eeb9de4b6f19cca5879055cf0cbe4a`; all six required lanes and
  `checks` passed. This result is scoped to that SHA and does not change the
  status of PR #177 or validate later changes.
- The operator identity was general SSO `AdministratorAccess`/`CodexAdmin`.
  No IAM changes were made. A read-only remote SSM preflight confirmed the
  expected QA hostname, remote STS identity in the authorized account as
  `BakataQaSSMRole`, Python 3.12 and boto3 availability, absence of AWS CLI,
  an active BBA wrapper, and the prior report still `pending`. The preflight
  did not change QA.
- The existing IAM simulation continues to allow runtime `bedrock:InvokeModel`
  for GPT-OSS 120B, GPT-OSS 20B and Nova 2 Lite. For
  `BakataQaSSMRole`, `s3:GetObjectVersion` remains `implicitDeny`. No Bedrock
  inference, S3 object-body read, import, or QA mutation occurred in this
  session.
- Local candidate `f50eb34` removes the wrapper's AWS CLI dependency by using
  boto3 with the fixed QA bucket/key and requested `VersionId`; its 10 mocked
  infrastructure tests pass. It is not deployed and has not been run against
  AWS. This does not resolve the role's `s3:GetObjectVersion` denial or
  authorize an IAM change.
- Inference and commerce-operation spend in this session: USD 0. SSM and
  GitHub Actions costs were not reconciled. The previously noted Amazon
  Bedrock account-wide historical total remains account-wide and is not
  attributed to this session or a BBA run.

## Addendum — root boto3 preflight and single-version access design (2026-12-06)

- SSM de solo lectura `8919056d-0515-421e-b956-444a435a3105` confirmó en la
  instancia QA que `root` puede importar `boto3 1.34.46` y obtiene identidad
  `BakataQaSSMRole` en la cuenta autorizada `765761474007`.
- La simulación IAM, con el contexto `s3:VersionId` exacto, continúa en
  `implicitDeny` para `s3:GetObjectVersion` sobre el reporte sintético completo
  `runs/qa/bba-synthetic-full-v3-20261205T053000Z/result.json`. El reporte
  existente completó 12/12 agentes, requiere aprobación humana, tiene
  `commercial_authorized=false` y `actions_taken=[]`; no se repetirá la
  inferencia. No se hizo HEAD/GET, lectura del body, cambio IAM ni mutación QA.
- Una simulación separada con la política candidata, sin adjuntarla al rol,
  permitió la clave y versión exactas (`allowed`) y negó otra versión
  (`implicitDeny`). El permiso sigue sin estar desplegado.
- El candidato `infra/bba/qa-dashboard-import-access.json` propone permiso
  temporal condicionado a la cuenta, clave exacta del `run_id` y
  `s3:VersionId` exacto; solo `s3:GetObjectVersion`. Requiere change set,
  simulación positiva/negativa y borrar la pila tras importar. No está
  desplegado. Evidencia en
  `docs/evidence/bba-qa-boto3-root-preflight-2026-12-06.json`.
- Costo de inferencia/proveedor/operación comercial en esta revisión: USD 0.
  SSM y GitHub Actions no están reconciliados.

## Addendum — auditoría de seguridad del camino observado #177 (2026-12-06)

- Estado verificado por GitHub: #177 sigue OPEN/DRAFT, head
  `c0508ae0b97c2a5c24bc980ebbc97ea811e161a9`, base `88ab5db86eb335195b1c5f9c7aef50ca63dd49fc`,
  `DIRTY`, sin checks en el head actual. Full CI `47587858737` corresponde a
  `f8ffa18`, no a este head.
- En el árbol de #177, `lambda_handler.py` acepta el contrato observado y llama
  `run_agents` con `mode=observed`; ese árbol no contiene la guardia sintética.
  Los campos llegan a los prompts Bedrock y se escriben resultado y memoria.
  `commercial_authorized=false` bloquea acción comercial, no inferencia ni
  persistencia. La rama no es un harness offline y no debe ejecutarse.
- `input_loader.py` compara bytes con `VersionId`/SHA suministrados por el
  evento, pero recibos/digests de origen se validan solo por forma; no existe
  productor firmado/verificado, identidad de escritor autorizada ni continuidad
  entre páginas. La política incluida concede `s3:GetObject`, no
  `s3:GetObjectVersion`.
- En `main`, el handler actual acepta solo run-v1/v2 y la guardia de #205
  rechaza contexto no sintético antes de crear modelo/herramientas. Si se copia
  el handler de #177, `memory.claim` ocurre antes de `run_agents`, por lo que
  una combinación no sería libre de efectos aunque la guardia impida Bedrock.
  `BedrockAgentRunner.run` tampoco tiene su propia guardia; el uso productivo
  localizado es por `run_agents`.
- No se hicieron llamadas AWS/S3/Bedrock, no se procesó evidencia observada y
  no se modificaron IAM ni schedules. Mantener #177 bloqueado hasta disponer
  de productor autorizado, manifiesto/recibo confiable, pin byte/version,
  continuidad de lote y una autorización explícita para inferencia observada.

## Aclaración de integración — 2026-12-06

Los cortes y estados de PR anteriores son históricos, no instrucciones vigentes de ejecución. En la base `7f241386d20d474394cb27676fe82fe635b18724`, #201 se fusionó como `6132d53b` con CI exitoso y webhook desactivado por defecto; #177 se fusionó como `7f241386` después de reducir su alcance a validación offline del contrato observado (sin Lambda/S3/Bedrock, sin alterar #205). Ver `docs/bba-observed-contract-offline-2026-12-06.md`. Las alertas de la auditoría del antiguo handler observado se conservan como evidencia de la versión revisada, no describen el código integrado. #180 se cerró tras comprobar su inclusión en #185. #182 sigue pendiente de contrato remoto. El CI anterior de #208, 47652129573, aprobó seis lanes y checks; el nuevo candidato requiere CI exacto. Ninguna integración constituye autorización de deploy, inferencia observada, publicación ni cobro. Los bloqueos operativos de BPR, pagos y procedencia siguen abiertos.

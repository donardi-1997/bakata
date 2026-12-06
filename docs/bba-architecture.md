# BBA autonomous runtime — QA

## Current decision

Use one bounded Lambda worker invoked by a Standard Step Functions state
machine. The worker coordinates the twelve named roles through Bedrock Converse
client-side tools, passing the validated report/evidence projection from each
specialist to the director. The worker is independent of OpenCode and of the
developer computer after deployment.

The gated QA release, one-time synthetic acceptance, rollback and cleanup
procedure is documented in [`bba-qa-runbook.md`](bba-qa-runbook.md).

| Concern | Decision |
|---|---|
| Reasoning | `openai.gpt-oss-120b-1:0` with `reasoning_effort=low`: Director, Product Hunter, Market Analyst, Supplier Analyst, Financial Controller, Pricing Analyst, Growth Strategist, Ads Analyst. |
| Routine work | `openai.gpt-oss-20b-1:0`: Inventory Manager and Operations Manager. |
| Creative/CX | `us.amazon.nova-2-lite-v1:0`: Creative Strategist and Customer Experience. |
| Runtime/model API | Python 3.12 Lambda and Bedrock Runtime Converse; only the three authorized model IDs are accepted. GPT-OSS uses a strict-schema terminal report tool and low reasoning effort; Nova uses the same report tool without provider strict mode and validates it locally. Per-agent selection and at most one fallback are configurable with `BAKATA_BBA_MODEL_ASSIGNMENTS` and `BAKATA_BBA_MODEL_FALLBACKS`; both remain allowlisted. Luna and Ergo are excluded. |
| Orchestration | Standard Step Functions task with one Lambda invocation; Lambda performs the fixed 12-role pipeline. This avoids a distributed map of model calls that could amplify retries/costs. |
| Runtime release | Deterministic ZIP, content-addressed S3 key and pinned S3 version; CloudFormation change set updates the Lambda in place. IAM and Step Functions refer to the stable function ARN built from AWS pseudo parameters, avoiding transitive no-op updates when only Lambda code changes. |
| Persistence | DynamoDB on-demand table with SSE, PITR, TTL and deletion protection; one conditional global run lease, one digest-bound run lock, one agent checkpoint per role and a final summary. Checkpoints and run locks are retained for 30 days. S3 versioned bucket stores BIF input snapshots and result projections (90 days) and immutable-hash Lambda artifacts (365 days). |
| Scheduling | The QA-only EventBridge daily schedule is `DISABLED` until automated-delivery evidence and all operational gates pass. Its configured payload targets only `inputs/qa/current.json`, a synthetic fixture that is not commercial coverage; retries are zero. One-time QA smokes use unique schedules, pinned versioned synthetic input and `ActionAfterCompletion=DELETE`. |
| Observability | 30-day Lambda/Step Functions logs, privacy-minimized JSON, EMF counters and runtime/scheduler alarms. Per-agent telemetry records selected/used model IDs, request IDs, calls, latency, tokens, retries, fallback/error codes and uncertain outcomes. `cost_usd` remains null until account/model billing evidence is available. No prompts, tool payloads, generated report text, customer data or credentials are written to CloudWatch. |
| Tools | Candidate/evidence reads, stock report, deterministic IC-01 economics/CAC/portfolio, policy limits and prior agent/memory reads. No write tools exist. |
| Commercial safeguards | Each role separates cited `facts`, cited `hypotheses`, and `missing_data`; the dashboard validates and renders those separately. Output always requires a human; `actions_taken=[]`, spend/publication/Woo mutations disabled. The QA dashboard is a read-only recommendation and approval ledger, not an execution endpoint. |

## Why not AgentCore or Strands in the first runtime

The user permits AgentCore and other AWS services, but they are not required for
this bounded 12-role pipeline. Step Functions provides managed execution history
and scheduling integration; Lambda gives a small auditable boundary; the
Bedrock Converse tool adapter is explicit and has no extra framework dependency.
AgentCore is deferred until an evaluation demonstrates a concrete need for
managed memory/gateway/identity features beyond DynamoDB and the read-only
toolbox. Strands is deferred until its orchestration value outweighs another
runtime dependency and its retries/state behavior is benchmarked. SQS is not
used for this synchronous pipeline because it would add a second queue/retry
path; no independent asynchronous agent jobs currently require it.

## Bounded inference and recovery

- Maximum 12 agents; maximum 3 Converse requests, 2 read-only evidence tool
  calls and one terminal report submission per agent; maximum 36 requests and
  512 output tokens per request. Reserved Lambda
  concurrency is unavailable under the account's current minimum unreserved
  concurrency of 10; an atomic DynamoDB singleton lease allows one Bedrock run
  at a time. A second invocation exits before Bedrock.
- AWS SDK retry count is one attempt. Step Functions has no automatic task
  retry. The Converse adapter retries one time with bounded backoff only for
  explicit throttling/service-unavailable/model-not-ready errors. It can move to
  one configured, allowlisted fallback on those errors or explicit access/model
  resolution errors, within the same three-request per-agent budget. Transport
  timeouts and unknown errors are never retried or failed over because a request
  may have been billed or completed.
- DDB conditionally claims the global lease and each run ID, bound to the
  normalized input digest. A concurrent run is rejected before Bedrock. Each
  role's result is checkpointed before the next role can spend tokens. On an
  interrupted/stale run, the same run ID and exact input digest may resume from
  saved checkpoints, for at most three total attempts. A marked in-flight agent
  with no checkpoint becomes a blocked, uncertain outcome and is never invoked
  again. Completed/blocked checkpoints are reused; changed input and terminal
  duplicate runs fail closed. The active global lease is 30 minutes.
- Usage logs report actual Bedrock input/output/total tokens, request IDs,
  elapsed time, fallback/retry counts and sanitized errors. No hard-coded
  monetary rate is used; charge reconciliation is against AWS Billing/Cost
  Explorer.
- The system prompt pins the exact machine run/agent IDs and a compact report
  template (summary ≤180 characters, recommendation ≤220). GPT-OSS report
  submission is schema-constrained by Bedrock; Nova's report is validated by
  the same local contract. Wrong IDs, authorization flags, evidence references
  or malformed reports are blocked; malformed output is never repaired by
  another inference.
- Model citations use short per-run `EV-` aliases in tool results and are
  normalized to their source SHA-256 references before persistence.
- The same strict report contract is locally enforced for JSON and terminal
  tool submissions. Every fact/hypothesis must cite a known reference; the
  report's top-level references must contain the citations. The director sees
  only the previous roles' validated projections, then produces a human-review
  synthesis.

## Role ownership and handoffs

| Pipeline role | Decision responsibility / handoff |
|---|---|
| Product Hunter | BIF-shortlisted candidates only; identifies evidenced attributes and missing facts. |
| Market | Reviews supplied market evidence, freshness, comparability and coverage; no browsing. |
| Supplier | Reviews supplied supplier identity/terms; no supplier contact. |
| Financial Controller | Uses deterministic IC-01 campaign economics and portfolio calculations; does not invent costs. |
| Pricing | Reviews evidenced price inputs and deterministic economics; cannot change prices. |
| Growth | Suggests a bounded experiment only from evidence and deterministic gates; cannot authorize spend. |
| Creative | Produces a factual, review-only brief; unsupported product claims stay blocked. |
| Ads | Reviews experiment/CAC constraints; cannot publish or spend. |
| Inventory | Reports only dated/provenanced stock snapshots; unknown is not zero or available. |
| Operations | Reviews fulfillment/delivery evidence; cannot create orders or dispatch. |
| Customer Experience | Reviews supplied service/returns policy; cannot message customers or open tickets. |
| Director | Consumes the validated 11-role projections, deterministic finance and policy limits; states blockers/disagreements and never overrides gates. |

The runtime intentionally has no model-backed `developer` or `supervisor`
role. Code changes, security/CI review, release approval and operational
authorization remain human responsibilities; the Director is business-report
supervision only. BIF's input contract remains the merged PR #157 contract;
changes to that contract require coordination with its OC-5 owner rather than
duplicating BIF logic inside BBA.

## Report handoff boundary

The runtime writes the completed report to the versioned BBA result key and
returns the exact S3 `VersionId`; S3 assigns that identifier after the JSON body
is written, so the object cannot contain its own result version. The QA wrapper
accepts the run ID and version ID, derives the fixed key, verifies account,
version, export metadata, input digest and size, then adds the key/version to a
separate dashboard projection. Both the unmodified S3 body and projection are
retained in the private BBA backup. This removes routine JSON transfer between
machines, but remains an operator handoff: no S3 event, webhook, IAM expansion,
or automatic WordPress delivery is introduced.

Automatic BIF-to-BBA publication/delivery is not implemented. The offline BBA
consumer now accepts the OC-3 proposed `bakata-bif-observed-page-v1` source
artifact in addition to historical `bakata-bba-run-v1` and synthetic-gated
`bakata-bba-run-v2`. The observed page is adapted to the existing run context;
it does not create `run-v3` or reinterpret stored reports. The shared,
explicitly non-commercial fixture is
[`services/contracts/fixtures/bif-observed-page-v1.json`](../services/contracts/fixtures/bif-observed-page-v1.json).

Observed input is manual-only: the event must set `scheduled=false`, refer to
`inputs/qa/bif-observed/<batch-digest>-p<offset>.json`, and pin both
`input_version_id` and SHA-256 of the exact object bytes. BBA requests that
exact S3 version and binds the normalized input digest to the key, version and
byte hash, so recovery cannot silently reuse checkpoints from a different
version. Observed pages are limited to 20 candidates/128 KiB and 24-hour
freshness. Null stock remains unknown; reported prices stay unconverted strings
with no currency and do not enter COP economics; screening remains score-null,
zero-coverage and ineligible. No schedule, S3 event, IAM grant, producer,
publication or Bedrock run was added. The producer and its hash/receipt
verification remain OC-5 responsibilities; the consumer verifies the pinned
artifact bytes, not the upstream truth of source claims. A standalone page
cannot prove cross-page completeness or absence of duplicates in other pages,
so coverage remains false and no whole-batch inference is allowed.

The proposed transport still depends on an already-authorized writer and
versioned-object read access. Neither permission is inferred from the offline
fixture. Until OC-5 publishes the producer/manifest and OC-1 coordinates the
overlapping #169/#174 changes, the observed path is a tested compatibility
boundary, not an operational integration.

## BIF, Intelligence and WooCommerce boundary

BBA accepts the strict `bakata-bif-filter-v1` synthetic page contract and
reuses `intelligence.campaign_economics` and
`intelligence.experiment_portfolio`. Historical `run-v1` remains accepted;
`run-v2` additionally requires the `bakata-bif-screening-v1` fail-closed gate.
The BIF→BBA joint acceptance independently checks the exact `run-v1` or `run-v2`
envelope; v2 screening must match the deterministic insufficient-evidence
projection and cannot add a score, eligibility, campaign or spending authority.
The proposed observed page is a separate source input with
`provider_queries=0`, `commercial_authorized=false` and
`coverage_verified=false`. BBA will not turn a synthetic score into verified
demand, market share, a supplier quote, current stock or a sale decision.

The run packet contains a deterministic base/stress margin and maximum CAC when
explicit campaign assumptions exist. Missing cost, market or supplier facts
remain unknown and are presented as missing data rather than recommendations
disguised as verified results. QA WooCommerce is read-only; any future Woo adapter must use
WooCommerce CRUD/HPOS, retrieve only a minimized product projection and never
modify products/orders. Payment callback/reconciliation changes remain in BPR;
do not alter PR #156 or its Mercado Pago flows.

No named, verifiably authorized live product/competitor/supplier source is
currently connected to BIF. The runtime and QA dashboard can be proven with
fixtures, but a real commercial recommendation remains **BLOCKED** until a
source is separately authorized and its freshness/provenance are verified.

## Cost and resource lifecycle

The Lambda, Step Functions Standard state machine, DynamoDB on-demand/PITR,
S3 object/version storage and CloudWatch log retention can incur charges.
There is no reserved model throughput, NAT gateway, ECS task, always-on
container or idle model endpoint. No periodic EventBridge schedule is enabled;
only the bounded, auto-deleting smoke is allowed for acceptance. Before
temporary tests, record the template/stack IDs and
delete only the named BBA test resources after keeping required evidence.
Persistent artifacts/table are not removed by deleting a test execution.

The account is the user's authorized `765761474007`; all BBA resources are
tagged `Project=BakataBBA`, `Environment=qa`, `ManagedBy=CloudFormation`.

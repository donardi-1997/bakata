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
| Runtime/model API | Python 3.12 Lambda and Bedrock Runtime Converse; only the three explicit model IDs are accepted. GPT-OSS uses a strict-schema terminal report tool and low reasoning effort; Nova uses the same report tool without provider strict mode and validates it locally. There is no model fallback. Overrides are per agent and allowlisted. |
| Orchestration | Standard Step Functions task with one Lambda invocation; Lambda performs the fixed 12-role pipeline. This avoids a distributed map of model calls that could amplify retries/costs. |
| Runtime release | Deterministic ZIP, content-addressed S3 key and pinned S3 version; CloudFormation change set updates the Lambda in place. IAM and Step Functions refer to the stable function ARN built from AWS pseudo parameters, avoiding transitive no-op updates when only Lambda code changes. |
| Persistence | DynamoDB on-demand table with SSE, PITR, TTL and deletion protection; one conditional global run lease, one idempotent run lock, one agent checkpoint per role, final summary, token usage and 30-day retention. S3 versioned bucket stores BIF input snapshots (90 days), result projections (90 days) and immutable-hash Lambda artifacts (365 days). |
| Scheduling | The QA-only EventBridge daily schedule is `DISABLED` until automated-delivery evidence and all operational gates pass. Its configured payload targets only `inputs/qa/current.json`, a synthetic fixture that is not commercial coverage; retries are zero. One-time QA smokes use unique schedules, pinned versioned synthetic input and `ActionAfterCompletion=DELETE`. |
| Observability | 30-day Lambda/Step Functions logs, privacy-minimized JSON, EMF counters and a Lambda error alarm. No prompts, tool payloads, generated report text, customer data or credentials are written to CloudWatch. |
| Tools | Candidate/evidence reads, stock report, deterministic IC-01 economics/CAC/portfolio, policy limits and prior agent/memory reads. No write tools exist. |
| Commercial safeguards | Output schema always requires a human; `actions_taken=[]`, spend/publication/Woo mutations disabled. The QA dashboard is a read-only recommendation and approval ledger, not an execution endpoint. |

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
  retry. A request whose transport result is ambiguous is marked uncertain and
  is not replayed automatically.
- DDB conditionally claims the global lease and each run ID. A concurrent or
  duplicate run is rejected before Bedrock. Agent results checkpoint after each
  completed role. An unresolved `running` lock expires after one day; the global
  lease expires after 30 minutes (twice the Lambda hard timeout). An operator creates a new run ID after
  reviewing the last checkpoints rather than blindly repeating a possibly
  billed request.
- Usage logs report actual Bedrock input/output/total tokens and request IDs.
  No hard-coded monetary rate is used; charge reconciliation is against AWS
  Billing/Cost Explorer.
- The system prompt pins the exact machine run/agent IDs and a compact report
  template (summary ≤180 characters, recommendation ≤220). GPT-OSS report
  submission is schema-constrained by Bedrock; Nova's report is validated by
  the same local contract. Wrong IDs, authorization flags, evidence references
  or malformed reports are blocked; malformed output is never repaired by
  another inference.
- Model citations use short per-run `EV-` aliases in tool results and are
  normalized to their source SHA-256 references before persistence.

## BIF, Intelligence and WooCommerce boundary

BBA accepts the strict `bakata-bif-filter-v1` page contract and reuses
`intelligence.campaign_economics` and `intelligence.experiment_portfolio`.
Current accepted input is synthetic only: `provider_queries=0`,
`commercial_authorized=false`, `coverage_verified=false`. BBA will not turn a
synthetic score into verified demand, market share, a supplier quote, current
stock or a sale decision.

The run packet contains a deterministic base/stress margin and maximum CAC when
explicit campaign assumptions exist. Missing cost, market or supplier facts
remain unknown. QA WooCommerce is read-only; any future Woo adapter must use
WooCommerce CRUD/HPOS, retrieve only a minimized product projection and never
modify products/orders. Payment callback/reconciliation changes remain outside
BBA scope. PR #156 was closed without merge; selected BQI material was
recovered in #166 and merged as code. That recovery does not authorize BBA to
operate or change payment flows.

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

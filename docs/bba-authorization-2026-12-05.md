# BPR/BBA authorization record — 2026-12-05

This file records the user's explicit, persistent operational authorization.
It contains no credentials. It does not grant access beyond the scope below.

**Status note (2026-12-05):** PR #156 was closed without merge and selected
recovery material was merged as code in #166. That code merge does not extend
this authorization, transfer BBA's AWS scope, or permit changes to active QA,
production, DNS or payment operations.

## AWS scope

- Account: `765761474007`
- Named profile: `bakata`
- Preferred region: `us-east-1`
- Authorized: create, configure, deploy, test and remove resources dedicated
  exclusively to BBA; use Bedrock, AgentCore, Lambda, Step Functions,
  EventBridge, SQS, DynamoDB, S3, CloudWatch and least-privilege IAM.
- QA scope: instance `bakata-qa-2gb`, host alias `bakata-qa`, expected hostname
  `ip-172-26-4-126`, URL `https://qa.bakata.store`, candidate runtime
  `/opt/bakata-qa/candidate`. QA changes require lock, backup, preflight,
  approved wrapper and rollback. Preserve Basic Auth, database isolation and
  AWS safeguards.
- Explicit exclusions: production, Dev, DNS, PR #156, real charges, ads,
  commercial email, supplier orders and dispatches. Do not create unnecessary
  permanent credentials or expose secrets. Do not request additional model
  agreements. No merge without approval.

## Model scope

Only these authorized models may be used; never fall back to Luna or Ergo:

| Role | Bedrock model ID |
|---|---|
| Reasoning, direction, product/market/supplier intelligence, finance, pricing, growth, ads | `openai.gpt-oss-120b-1:0` |
| Inventory and routine operations | `openai.gpt-oss-20b-1:0` |
| Creative and customer experience | `us.amazon.nova-2-lite-v1:0` |

The user authorizes real inference and tool/coordinator tests; do not withhold
an authorized test solely because of estimated cost. Record actual Bedrock token
usage, request identifiers and any supported billing evidence; keep model turns,
tool calls and total requests bounded, remove unnecessary temporary resources,
and do not automatically repeat an ambiguous inference. Keep `cost_usd` null
until an account/model billing export supports an evidenced monetary amount.

## Verification before resource operations

On 2026-12-05, `aws --profile bakata sts get-caller-identity` returned account
`765761474007` and an assumed `AWSReservedSSO_CodexAdmin` role. The matching
IAM role policy simulation returned `allowed` with no missing context for:
`bedrock:InvokeModel`, Lambda create/update/delete, Step Functions create/start,
EventBridge rule/target writes, SQS create/send, DynamoDB create/put, S3
create/put, CloudWatch Logs create, IAM role create/pass-role and
CloudFormation create. This is simulation evidence, not a substitute for
service-level checks or stack-specific authorization.

`GetFoundationModelAvailability` in `us-east-1` returned
`AVAILABLE/AUTHORIZED/AVAILABLE/AVAILABLE` for all three IDs above. Catalog,
authorization and quota do not substitute for an actual inference test.

SSH confirmed hostname `ip-172-26-4-126`. Direct `ubuntu` traversal of
`/opt/bakata-qa/candidate` is denied because `/opt/bakata-qa` is mode `0700`,
owned by root. `sudo -n -l` reports the host grants the SSH user passwordless
sudo; use only narrow, read-only preflight commands initially, then the
approved deployment wrapper. No QA files or services have been changed by
this record.

## Goal persistence

The session did not expose a `/goal` read/write tool (tool discovery returned
no goal-management operation). This versioned project record is the durable
fallback. Re-check session goal tooling after a future context compaction.

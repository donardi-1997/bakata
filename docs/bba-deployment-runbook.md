# BBA QA deployment and operation runbook

## Preflight gates

1. Use AWS CLI profile `bakata`, region `us-east-1`; verify STS account
   `765761474007`, SSO role and effective service actions. Never print tokens,
   credentials or WordPress configuration.
2. Confirm QA host `ip-172-26-4-126`, candidate SHA and current `git status`.
   Preserve pre-existing worktree changes. Confirm Basic Auth, QA DB volume,
   current container health and correct backup/restore path.
3. Re-run BBA unit tests and build a deterministic runtime zip. The uploaded
   S3 key includes its SHA-256, bucket versioning is enabled, and the template
   is validated before stack changes. Do not reuse an existing Research or
   Engineering resource.
4. For QA application changes, acquire the BBA QA deployment lock, record the
   candidate SHA/dirty-entry count without changing it, and invoke only
   `scripts/bba-qa-deploy.sh`. It verifies the QA host, pinned WordPress image,
   named DB/data volumes, healthy DB, QA URL and unauthenticated Basic Auth
   challenge. Before mutation it stores a private mode-0600 snapshot of the two
   BBA options and plugin-active state plus the exact plugin artifact; it does
   not copy the whole database, which could contain customer data. It installs
   only `bakata-agent-dashboard`, imports only a contract-validated synthetic
   report, checks PHP, plugin activation, report/review state and a read-only
   WooCommerce CRUD sample, then rechecks Basic Auth. On failure it restores
   only BBA plugin/options; it never restores a stale database or changes the
   dirty candidate checkout.

## Runtime input and test

1. Export one bounded BIF page to the exact S3 key `inputs/qa/current.json`.
   Require `mode=synthetic` until a source authorization and BIF evidence review
   permit observed inputs; keep provider calls at zero and coverage false.
2. Start the Step Functions state machine with
   `{"input_ref":"inputs/qa/current.json"}`. A conditional DynamoDB lease blocks
   concurrent runs globally and duplicate run IDs. Do not resend a request
   whose result is uncertain. The account has a total Lambda concurrency limit
   of 10; do not change that shared quota.
3. Confirm 12 agent outcomes, selected/used model IDs, per-agent request and
   tool counts, latency, retry/fallback/error codes, token totals, DynamoDB
   checkpoints, S3 result version and CloudWatch status. Inspect only synthetic
   outputs. No direct Woo write is permitted.
4. A scheduled run uses a unique UTC schedule ID, exact input object key, one
   attempt, one DynamoDB singleton lease and one 12-agent pipeline. Keep the
   daily schedule disabled until its source file and freshness controls are
   reviewed. For a scheduler smoke, create a one-time BBA-only schedule,
    observe one execution, then delete that temporary schedule.
5. An interrupted run may resume only with the same run ID and input digest.
   The runtime reuses checkpoints, blocks an uncertain in-flight role without
   repeating its model request, and caps recovery at three attempts. Terminal
   duplicate runs and changed input digests are rejected. Do not create a fresh
   run ID merely to bypass a recovery lock.

## QA dashboard and rollback

The dashboard is a separate BBA plugin. It is capability-protected
(`manage_options`), validates a bounded report envelope and evidence hashes,
and records a reviewer decision as an audit event. Approval does not publish a
product, change price, start advertising, send email, create/charge an order,
call a supplier or dispatch. All commercial adapters remain absent/disabled.

Before plugin activation, keep the exact BBA plugin artifact and BBA-specific
option/activation snapshot privately under `/var/backups/bba-qa/<backup-id>`.
Use `deploy <archive> <sha256>` for plugin release. Before importing a report,
verify `boto3` under root and the exact QA host STS role, then use
`infra/bba/qa-dashboard-import-access.json` to grant `s3:GetObjectVersion` for
one exact result key and its exact `s3:VersionId`. Review a CloudFormation
change set that adds only `BbaQaPinnedReportReadPolicy`; do not grant the whole
`runs/qa/*` prefix. The template has an account guard. Delete the temporary
access stack and verify the role policy is gone after success, failure,
rollback, or abandonment when no further read is required; never leave the
grant attached indefinitely.
Before creating the stack, verify both the stack name and inline role-policy
name are unused; stop rather than overwrite or adopt existing state.

Import an accepted completed synthetic report from its immutable version with
`sudo bash /opt/bakata-qa/bba/scripts/bba-qa-deploy.sh import-s3 <run-id> <result-version-id>`.
The wrapper checks the QA-host AWS account, pinned version, expected bucket
owner and BBA export metadata; it does not copy JSON between machines or enable
recurrence. The dashboard stores the exact result key/version beside the
validated report. Use `status` for a read-only check and `rollback <backup-id>`
for scoped rollback. A whole-database restore is not part of this procedure
because it could overwrite unrelated QA payment work.

## Cost, errors and cleanup

Each run records Bedrock token totals, request IDs, per-agent latency and
bounded retry/fallback/error telemetry. Review AWS Billing/Cost Explorer
separately; the runtime does not invent a per-token rate. An atomic
DynamoDB lease serializes runs because reserving Lambda concurrency would
violate the account's minimum 10 unreserved slots. Requests are bounded at 36
per run (three turns per role); each role can make at most two read-only
evidence calls plus one terminal report call, for at most 36 tool calls total.
Output is capped at 512 tokens/request. SDK retries are one attempt; the
application retries a single explicit recoverable provider error and permits at
most one approved fallback inside the same request budget. Ambiguous transport
timeouts are not retried; Step Functions retries are disabled.

For a temporary test, delete only the named `bakata-bba-qa-*` schedule/state
machine/Lambda/logs/table objects created for that test after preserving the
requested evidence. The persistent storage bucket retains versioned code,
input/output evidence by lifecycle. To delete the permanent table, first
disable DynamoDB deletion protection in a reviewed stack update; never remove
unrelated `bakata-research-*` stacks, QA, Dev or production resources.

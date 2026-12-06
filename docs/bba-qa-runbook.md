# BBA QA runtime release and acceptance runbook

This runbook applies only to the BBA-owned resources in AWS account
`765761474007`, region `us-east-1`. It does not authorize a production or Dev
deployment or a commercial action. The QA daily schedule is currently
`DISABLED`; any future recurring operation is report-only and still requires
human review before a commercial decision.

The deployed BBA Lambda has no repository checkout or shell, so it cannot run
the local BCI CLI. OpenCode/Codex/BBA development agents working in a checkout
use `python scripts/bci.py fast` during edits and require Full CI evidence for
the reviewed commit SHA before release; the Lambda's own tests and deterministic
package checks below remain additional BBA-specific gates.
The optional `python scripts/bci.py control` is a CI performance measurement
only; it reruns all six Full CI lanes serially after the required parallel gate
and is not needed for routine BBA acceptance.

## Preflight

1. Require a reviewed BBA commit and passing PR checks. Run the BBA unit suite
   and deterministic package builder:

   ```sh
   PYTHONDONTWRITEBYTECODE=1 python -B -m unittest discover -s services/bba/tests -v
   python -B services/bba/scripts/package_lambda.py --output /tmp/bba-runtime.zip
   ```

2. Verify the active AWS identity is account `765761474007` and the region is
   `us-east-1`. Confirm stack `bakata-bba-qa-runtime` is stable, the data bucket
   is private/versioned/encrypted, DynamoDB PITR and deletion protection are
   enabled, and the scheduler role trust is restricted to the exact QA schedule
   and account. The account's Lambda concurrency quota is 10, all of which must
   remain unreserved; do not configure reserved concurrency for this function.
   Instead, verify DynamoDB's conditional `LOCK#GLOBAL` lease rejects a second
   run before any Bedrock request. The schedule must target only the QA state
    machine with zero retries. Keep the recurring schedule `DISABLED` until
    automatic delivery, persistence/recovery, alerting and commercial-source
    gates are separately evidenced and reviewed; a manual Step Functions start
    is not proof of Scheduler delivery. `AWS::Scheduler::Schedule` does not
    accept a `Tags` property in the deployed CloudFormation resource schema; the
    infrastructure test guards against adding one.
    When synchronizing the disabled policy, inspect the change set first and
    require exactly one in-place `Modify` of `BbaDailySchedule`
    (`Replacement=False`). After execution require stack `UPDATE_COMPLETE`,
    `get-schedule` state `DISABLED`, and no running state-machine executions.
    The 2026-12-05 sync followed this boundary; its recorded evidence is
    `docs/evidence/bba-schedule-gates-disabled-2026-12-05.json`.
3. Do not proceed if the input is not an authorized synthetic fixture or a
   separately approved BIF snapshot. The current acceptance fixture has
   `provider_queries=0`, `coverage_verified=false`, and
   `commercial_authorized=false`.

## Immutable Lambda release

1. Compute `sha256` over the final ZIP. The only release key is
   `releases/<sha256>/bba-runtime.zip`; never overwrite an existing content
   address. Upload with SSE-S3 to the BBA bucket and record the S3 `VersionId`.
   Download that exact version and independently verify its SHA-256.
2. Create a CloudFormation change set for `bakata-bba-qa-runtime`, preserving
   `DataBucketName` and `MemoryDeletionProtection=true`, and setting
   `LambdaArtifactKey`, `LambdaArtifactVersion` and `RuntimeCodeSha256`.
3. Inspect every `ResourceChange` before execution. For a code-only release it
   must contain exactly one in-place `Modify` of `BbaRuntimeFunction`, with
   `Replacement=False`; stop on any other resource, replacement, permission
   expansion or unexplained change.
4. If CloudFormation proposes transitive IAM/Step Functions updates because of
   a runtime ARN dependency, do not execute the mixed release. First use the
   reviewed stable-ARN template refactor as its own change set; verify it keeps
   the exact same invoke resource and state-machine definition. Then create a
   fresh release change set and require the Lambda-only condition above.
5. Execute only the reviewed change set, wait for `UPDATE_COMPLETE`, and verify
   the Lambda `CodeSha256`, environment digest, artifact key/version and stack
   parameters. Keep the prior immutable artifact/version available for rollback.

## Synthetic twelve-agent acceptance

1. Upload or select an immutable version of the approved synthetic input under
   `inputs/qa/`. Record its key, version ID and SHA-256.
2. Create one unique EventBridge one-time schedule targeting the BBA state
   machine. Set `scheduled=true`, reference that input key, and use
   `<aws.scheduler.scheduled-time>` for `scheduled_time`. Set
   `MaximumRetryAttempts=0` and `ActionAfterCompletion=DELETE`. Choose a future
   UTC instant. Do not change the daily schedule as part of this isolated
   acceptance run.
3. Confirm the execution used the new schedule-derived run ID and completes all
   twelve roles. Record selected and actually used model IDs, including any
   bounded fallback. Require the report's `source_snapshot` key, S3 `VersionId` and
   SHA-256 to exactly match the selected fixture; stop if they differ. Preserve
   the execution ARN, sanitized request IDs, per-model token totals, status, and
   result S3 version in evidence. Verify twelve DynamoDB agent checkpoints,
   PITR/deletion protection, and the report's
   `human_approval_required=true`, `execution_enabled=false`,
   `commercial_authorized=false`, and `actions_taken=[]`.
4. Confirm the one-time schedule was deleted. Check sanitized CloudWatch
   metadata and the runtime/scheduler alarms only; do not export prompts,
   raw model output, credentials, or customer data.
5. A duplicate delivery while a run is active or after it finished is rejected
   before Bedrock. If the runtime records an interrupted/stale run, checkpoint
   recovery accepts only the same run ID and exact input digest, reuses completed
   checkpoints, blocks an agent whose outcome is uncertain, and stops after
   three total attempts. Do not create a new run ID as a recovery shortcut or
   manually retry a timeout/ambiguous Bedrock call. For a terminal partial result,
   inspect checkpoints and sanitized errors first; any new acceptance attempt
   requires an explicit operator decision and a fresh run ID/input snapshot.
6. Record real token usage and request IDs. Keep `cost_usd=null` until an
   account/model billing export supports an evidenced monetary total.
7. The runtime prompt supplies each role's exact tool allowlist. An
   out-of-allowlist batch is returned as a generic error tool result without
   executing any requested evidence tool; the model gets at most one correction
   opportunity within the existing three-turn limit. A final report requested
   alongside evidence tools is rejected separately (allowlisted read-only
   evidence calls may still execute); repeated invalid batches fail closed.
   Never increase turn, request or tool limits to force a complete run.

## QA dashboard import from the versioned result

Import only a synthetic report whose evidence confirms all twelve roles
completed, `commercial_authorized=false`, `execution_enabled=false`,
`actions_taken=[]`, and human review is required. Do not import a partial report
with an uncertain model/tool outcome. The already-completed fixture
`bba-synthetic-full-v3-20261205T053000Z` is recorded in
`docs/evidence/bba-live-acceptance-12-agents-2026-12-05.json`; importing it does
not repeat its Bedrock run.

Before import, verify the QA host's root Python has `boto3` and its STS identity
is account `765761474007`, role `BakataQaSSMRole`. The read-only evidence is
`docs/evidence/bba-qa-boto3-root-preflight-2026-12-06.json`.

The S3 role currently lacks access. Do not grant a result-prefix permission.
Use `infra/bba/qa-dashboard-import-access.json` to create a temporary grant for
one run and one version. Create a CloudFormation change set in `us-east-1` with
these exact parameters for the selected fixture:

```sh
aws cloudformation create-change-set \
  --stack-name bakata-bba-qa-report-read \
  --change-set-name grant-bba-synthetic-full-v3-20261205 \
  --change-set-type CREATE \
  --template-body file://infra/bba/qa-dashboard-import-access.json \
  --parameters \
    ParameterKey=RunId,ParameterValue=bba-synthetic-full-v3-20261205T053000Z \
    ParameterKey=ResultVersionId,ParameterValue=vBwdU2.D3d7avEkUI5uwE8wb3yrf2jlf \
  --capabilities CAPABILITY_IAM \
    --region us-east-1
```

Before creating the change set, verify that the stack name does not already
exist and that `BakataQaSSMRole` has no inline policy named
`BbaQaPinnedReportRead`; stop rather than overwrite or adopt any existing state.
The read-only preflight recorded both as absent at
`2026-12-06T10:23:22Z`.

Wait for change-set creation and inspect it. Require exactly one `Add` of
`BbaQaPinnedReportReadPolicy`, no replacement; on any mismatch, stop. Execute
only that reviewed change set. Then require stack output
`AuthorizedAccountMatch=true`. IAM-simulate `s3:GetObjectVersion` on the exact
resource and exact `s3:VersionId`; require `allowed`. Repeat with a different
version and require it is not allowed. Stop if either result differs.

Then import its exact version on the authorized QA host without copying a JSON
file between machines:

```sh
sudo bash /opt/bakata-qa/bba/scripts/bba-qa-deploy.sh \
  import-s3 <run-id> <s3-result-version-id>
```

The wrapper derives only `runs/qa/<run-id>/result.json` in the fixed BBA QA
bucket and uses the QA host's existing Python `boto3` credential chain (no AWS
CLI dependency). It checks the exact AWS account, sends `ExpectedBucketOwner`
and the requested `VersionId` on both HEAD and GET, and verifies the returned
version, BBA export metadata, encryption marker, input digest and 1–128 KiB
content/body bounds. It then validates the synthetic report and saves private
copies of the exact S3 body and the dashboard projection in a BBA-only backup.
The dashboard projection carries the source S3 key/version for review. The
wrapper leaves review `pending`, runs a read-only WooCommerce postflight, and
automatically restores BBA state on failure. Retain the generated backup ID;
use the wrapper's `rollback <backup-id>` on a reviewed recovery. Do not use
direct `wp option update`, SQL or an unguarded plugin copy.

Delete the temporary CloudFormation access stack and verify its inline role
policy is gone after the import and read-only WooCommerce postflight, after any
rollback, or whenever the import is abandoned or fails and more S3 reads are no
longer needed. Do not leave the temporary grant attached indefinitely. The
template only grants `s3:GetObjectVersion` for the exact object key and exact
`s3:VersionId`; it does not allow listing or another version. Never widen it to
`runs/qa/*` or bypass the account guard by using IMDS credentials. This access
stack does not deploy the wrapper, mutate QA, or create a delivery service. Do
not work around any failure by moving raw JSON through chat or temporary public
storage.
Initial plugin deployment can still use the existing BBA-only `deploy` command.
The S3 import is an operator handoff, not proof of automatic report delivery to
WordPress; end-to-end recurring dashboard delivery remains a pilot gate.

The Bakatá Agents panel keeps each run's review state independently. A new
scheduled report starts `pending` but does not block another scheduled run;
the panel shows every pending run and its agent summaries. Marking a report
reviewed or rejected records only that human decision and never approves a
product, price, advertisement or operational action. It retains up to 30 full
report bodies and compacts older resolved entries into bounded audit records
(up to 5,000) without evicting pending decisions. Full run evidence remains in
versioned S3 when `s3_result_ref` is present. If the bounded panel history is
full, import fails closed instead of overwriting an earlier review.

The current `inputs/qa/current.json` is explicitly tagged synthetic and
`commercial-authorized=false`. Daily QA executions using it validate the
runtime, persistence and dashboard contract only; they do not constitute
commercial research or a basis for publishing, pricing or ad spend.

## Rollback and cleanup

- Roll back by creating and reviewing a Lambda-only change set pinned to the
  previous immutable S3 key, version and SHA-256. Do not delete or replace the
  DynamoDB table as part of code rollback.
- Use PITR only through a separately reviewed recovery procedure. Preserve the
  run evidence and existing backups.
- One-time schedules self-delete. Remove only explicitly named, temporary BBA
  test resources after retaining their evidence. Keep versioned release/input
  objects under their configured lifecycle policy.
- Never enable commercial writes, product publication, price changes,
  advertising, commercial email, orders, charges or dispatch through this
  runbook. Human approval remains mandatory.

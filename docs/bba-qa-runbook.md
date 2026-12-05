# BBA QA runtime release and acceptance runbook

This runbook applies only to the BBA-owned resources in AWS account
`765761474007`, region `us-east-1`. It does not authorize a production or Dev
deployment or a commercial action. The QA daily schedule may run report-only
agent work independently of human review; publishing, price changes, ads and
other sensitive operations remain gated by explicit human authorization.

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
   twelve roles. Require the report's `source_snapshot` key, S3 `VersionId` and
   SHA-256 to exactly match the selected fixture; stop if they differ. Preserve
   the execution ARN, sanitized request IDs, per-model token totals, status, and
   result S3 version in evidence. Verify twelve DynamoDB agent checkpoints,
   PITR/deletion protection, and the report's
   `human_approval_required=true`, `execution_enabled=false`,
   `commercial_authorized=false`, and `actions_taken=[]`.
4. Confirm the one-time schedule was deleted. Check sanitized CloudWatch
   metadata and the runtime/scheduler alarms only; do not export prompts,
   raw model output, credentials, or customer data.
5. If the run is partial or an invocation is ambiguous, do not replay the same
   run ID or retry a billed model request. Review the checkpoint and sanitized
   failure reason first. A new bounded acceptance attempt requires a new run ID
   and one-time schedule.
6. Record real token usage and request IDs. Keep `cost_usd=null` until an
   account/model billing export supports an evidenced monetary total.
7. The runtime prompt supplies each role's exact tool allowlist. An
   out-of-allowlist batch is returned as a generic error tool result without
   executing any requested evidence tool; the model gets at most one correction
   opportunity within the existing three-turn limit. A final report requested
   alongside evidence tools is rejected separately (allowlisted read-only
   evidence calls may still execute); repeated invalid batches fail closed.
   Never increase turn, request or tool limits to force a complete run.

## Optional QA dashboard import

After a synthetic run completes all twelve roles, the report may be imported
through the reviewed `scripts/bba-qa-deploy.sh` wrapper at
`/opt/bakata-qa/bba/scripts/bba-qa-deploy.sh` on the authorized QA host. Build
an archive containing only `bakata-agent-dashboard/`, pass the archive SHA-256
and the full synthetic result JSON to the wrapper's `deploy` command, and retain
the generated backup ID. The wrapper enforces the QA identity, Basic Auth,
database health, exclusive lock, preflight, private backup, report validation,
read-only WooCommerce check and automatic rollback. Do not use direct
`wp option update`, SQL, or an unguarded plugin copy. If postflight fails, use
the recorded BBA backup ID with the wrapper's `rollback` command.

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

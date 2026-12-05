# BCI-07/08 — Release promotion and security (offline candidate)

## Observed architecture and blockers

At main 0a7b7e8, ci.yml combines checks with deploy_dev. The existing
SSM document Bakata-DeployDev calls /usr/local/sbin/bakata-deploy-dev.
The script uses a lock, verifies main ancestry and fast-forward only,
then checks dev.bakata.store (401 expected). Older SHAs are skipped,
not rolled back. It does not prove production deployment or recovery.
The repository's AWS readiness document separately identifies production;
do not infer a live target from its name. BQI is not available in an open
PR at inspection. No role, environment, secret or deployment is enabled.

## Proposed separation

| Stage | Authority and evidence |
|---|---|
| CI | Read-only PR and push checks, stable aggregate at exact SHA |
| QA | BQI deploy/start role only; synthetic data; acceptance report tied to same SHA and immutable artifacts |
| Production plan | Verify trusted GitHub runs (repo, workflow identity, head SHA, conclusion, attempt), QA receipt and verified backup of currently deployed SHA |
| Approval | Protected production environment, allowed main only, independent reviewer and no self-approval where supported |
| Deploy | Separate manually dispatched CD, exact SHA, exclusive lock, job-scoped OIDC, current SHA recheck, preflight and health checks |
| Recovery | Stop further releases; approved rollback with compatible DB/code and tested restore; reconcile uncertain effects before retries |

The offline release contract verifies consistency of CI, QA, backup and
approval evidence, including exact SHA, distinct IDs, environment, status,
digests, freshness (24 h) and ordering. It returns NO-GO even on a valid
record (CLI exit 3): JSON is not authenticated approval or proof of backup.
A live verifier must retrieve evidence from trusted APIs/storage, verify
immutable digests and run identity, ensure target is approved main, verify
fresh backup/current production SHA again under lock, and fail on missing
permissions, incomplete pagination, stale or ambiguous observations.
Do not upload self-asserted evidence and treat it as authorization.

## Security plan

- Separate GitHub environments qa, production, research-publish; verify
  repository-ID subject claim with actual token metadata in a controlled
  test (never log token). Exact aud and sub, no wildcard. Candidate subjects
  in infra/ci/bci-security-policy.json derive from existing trust examples.
- Separate IAM roles by environment and operation; production cannot provision
  QA; QA cannot send production commands, read production secrets or access
  production DB/backups. Restrict SSM document and instance ARN, region and
  deployment identity; short 900s requested STS session, no static keys.
- Migrate ECR publisher from openCode branch and typed SYNTHETIC to reviewed
  immutable commit, dedicated approved environment, job-level OIDC and exact
  repository ARN allowlist. Existing publication role not changed.
- Restrict environment deployment branches to protected main and require
  reviewers if supported by repository visibility/plan. Verify effective
  configuration before activation; fail closed if unavailable.
- Keep PR tokens contents:read, no secrets for untrusted code, full action SHA
  pins, no pull_request_target. Review provenance, reusable workflows and
  transitive actions separately. Never use a privileged workflow_run to
  execute untrusted PR artifacts/code.
- Production and rollback share one concurrency/host lock; never cancel an
  active deployment. Reconcile SSM timeout before retry. Backups and restore
  drill must be validated on compatible data; existing fast-forward script
  cannot implement rollback. No automatic destructive database rollback.

## Implementation now

The independent bci-release-security.yml runs only offline tests and static
literal inventory. The scanner rejects unpinned external action references,
unexpected literal write grants, write-all, and literal pull_request_target.
It is intentionally not a general YAML parser; inline maps, anchors,
indirect permissions and arbitrary shell effects need actionlint and
manual review. Existing ci.yml deploy_dev and research-image-publish.yml
workflow-wide OIDC are documented exceptions, not approval. Existing
workflows and IAM/SSM files are unchanged.

## Cutover gates (all pending)

1. Merge/review RC2 and BQI without accidental production deployment.
2. Prove parallel CI and specialized suites aggregate on exact SHA.
3. Prove QA isolation, authenticated receipts, release acceptance and restore.
4. Verify actual production target and GitHub environment settings/IAM trust.
5. Explicit authorization to disable legacy auto-CD before enabling new CD;
   never run two deploy controllers concurrently.
6. Install and test production-specific SSM document/script and rollback
   under an isolated rehearsal; then authorize live cutover separately.

No AWS API, DNS, SSM, ECR publication or deployment is performed by this PR.

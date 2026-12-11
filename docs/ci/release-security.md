# BCI security and deployment boundary

## Observed deployment architecture and limits

Historically, `ci.yml` combined checks with `deploy_dev`; `main` subsequently
retired that job because the legacy node receives public store traffic. The
repository may still contain an SSM document or script with the old name; do
not infer a live or safe target from a resource name. No role, environment,
secret or deployment was enabled by BCI.

If release promotion is redesigned later, retain this separation:

| Stage | Required boundary |
|---|---|
| CI | Read-only PR/push validation, stable exact-SHA aggregate. |
| QA | Synthetic data, isolated BQI deploy/start role, acceptance receipt tied to the same SHA and immutable artifacts. |
| Production plan | Verify trusted run identity/repository/workflow/SHA/conclusion/attempt, QA receipt and backup of the currently deployed SHA. |
| Approval | Protected production environment, protected main, independent review and no self-approval where supported. |
| Deploy | Explicit dispatch, exact SHA, exclusive lock, job-scoped OIDC, under-lock SHA recheck, preflight and health checks. |
| Recovery | Stop new releases, approved rollback only with compatible DB/code and tested restore; reconcile uncertain effects before retries. |

The offline release contract checks structure, IDs, exact SHA, environment,
status, digest, freshness (24 hours) and evidence order. It deliberately returns
NO-GO even for a consistent record because input JSON is not authenticated proof
of approval, CI, backup or deployment. A future live verifier must retrieve
trusted evidence from APIs/storage, validate immutable digests and full
pagination, and fail closed on missing permissions, stale/ambiguous results.

## Security requirements for any future AWS/CD change

- Keep candidate OIDC subjects exact (repo/environment), audience
  `sts.amazonaws.com`, and verify the actual token claims without logging a
  token. The current `infra/ci/bci-security-policy.json` is a candidate
  contract, not applied trust.
- Separate QA/production/research-publish roles and permissions; QA must not
  reach production commands, data, secrets or backups. Scope SSM document,
  instance and region; use short sessions and no static keys.
- Move research image publication only after reviewing branch protection,
  environment approval, role trust, repository ARN and exact inputs. Existing
  publisher authority is not part of the BCI task.
- Restrict deployment environments to protected main and reviewers where
  supported; verify effective settings before activation.
- Keep PR tokens read-only, no secrets for untrusted code, action pins by
  complete SHA, and no `pull_request_target` execution of PR code/artifacts.
  Review provenance and transitive/reusable actions separately.
- Production/rollback must share a lock and never cancel an active deploy.
  Reconcile SSM timeouts before retry; no automatic destructive DB rollback.

## Implemented validation (not cloud proof)

The mandatory `offline_contracts` lane runs the static workflow privilege/pin
inventory, the offline promotion-evidence negative controls and actionlint
against every workflow. A negative-control workflow proves actionlint rejects
a nonexistent dependency. The scanner is intentionally narrow: it does not
prove effective AWS trust, IAM policy, action provenance, environment
protection, or arbitrary shell behavior.

The current `ci.yml` has no deployment job and requests no OIDC permission.
Static contracts reject reintroducing the retired `deploy_dev` job or a CI
OIDC grant. BCI makes no AWS API calls and does not enable environments, roles,
secrets, publication or production/development deploys. The offline evidence
contract still returns NO-GO for any record because local JSON is
unauthenticated; it is not a CD authorization mechanism.

## Cutover gates (not authorized or completed)

1. Review PR #160 and BQI without unintended deploy/publication.
2. Prove Full CI and specialized suites aggregate on the exact SHA.
3. Prove QA isolation, authenticated receipts, acceptance and restore.
4. Verify the production target, environment rules, IAM trust and operator
   authorization.
5. Explicitly authorize disabling any legacy auto-CD before enabling a new
   controller; never run two deployment controllers at once.
6. Rehearse the production-specific document/script and recovery path in an
   isolated environment, then seek separate live cutover authorization.

No AWS API, DNS, SSM, ECR publication, runner provisioning or deployment is
performed by BCI.

## Alcance de la decisión BCO-10c

El propietario ha elegido una solicitud explícita única para el futuro canal BCO de producción. El contrato offline de preparación registra esa preferencia sin aprobar ningún despliegue ni certificar reglas activas. La tabla y los gates BCI/BPR anteriores siguen aplicables a sus mecanismos existentes; no se altera `infra/ci/bci-security-policy.json` ni las validaciones de promociones. Antes de activar otro canal, reconciliar las políticas y verificar la configuración efectiva. No se otorgan permisos ni se eluden restricciones de ejecución.

## Foundation topology transition (BCI v2 preparation)

The active reviewed topology is `foundation-six-v1`: six required parallel lanes plus `checks`. The BPR provenance verifier and Control require each required job exactly once, completed successfully. Known serial-control names are optional and cannot substitute for required parallel jobs. Unexpected or duplicate jobs fail closed. Offline parity tests bind these inventories to the current Foundation aggregate and structural validator. This does not change authorization, workflow execution, or deployment eligibility beyond rejecting ambiguous evidence.

Before introducing eight lanes (#213), bind the supported topology to authenticated, immutable source-SHA workflow evidence (not job presence, dates, or caller assertions), retain verification of reviewed six-lane history, and reject unknown versions and missing required jobs. Update the runtime gate, structural validator, BPR, Control and all consumers together with negative coverage and exact-SHA serial and parallel validation. No v2 topology is admitted by this preparatory change.

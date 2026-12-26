# Bakatá AWS operational readiness

> **Producción cambió.** Los datos vigentes del servidor están en [production.md](production.md): es `bakata-prod-4gb`. `bakata-dev-2gb` fue eliminado; donde este documento lo llame producción, es historia.

Updated 2026-11-30. Scope: `us-east-1`, isolated research environment only.
This document is the persistent checklist and evidence ledger for AWS-01–AWS-11.
It does not authorize production changes, provider traffic, or new spending.

## Current decision

**NO-GO for managed research runs and any Dropify/Dropi traffic.** The dormant
foundation remains deployed; the current read-only spot check found no running
tasks or services and only the pre-existing S3 Gateway endpoint. Merged PR #103
provides dormant proxy/worker package readers and candidate least-privilege task
roles; the exact-version readers remain offline libraries, not a deployed
runtime. The worker-side independent mTLS delivery, AWS
pair orchestration/watchdog integration, restore proof, and approved
observability remain incomplete. No secret, interface endpoint, or AWS proxy
task was created by this work.

Production `bakata.store` is a separate Lightsail instance. Do not attach it to
the research VPC, use its database, or copy production data into research.
Keep research changes on scoped initiative branches; do not merge to `main`
without explicit authorization.

## Offline credential-stage regression (2026-11-30)

All three exact-version readers (generic research credential, proxy package,
worker package) now require `VersionStages` to be a list of strings containing
the exact `AWSCURRENT` label. This rejects malformed values such as the string
`not-AWSCURRENT`, substring-like labels, and mixed-type lists. The regression
does not change AWS-06 status: no IAM, secret, task, or endpoint was exercised.
Local targeted verification passed 18 tests with mocked clients. GitHub Actions
Foundation checks, research credential validation, fixture materializer, local
lab, and catalog-package checks passed for PR #106; `deploy_dev` was skipped.
No AWS calls, credentials, or billable cloud resources were used. AWS test cost
observed: USD 0; GitHub Actions billing was not independently queried, and this
is not an estimate of future live validation.

## Account and live inventory (read-only, 2026-11-29; spot checks refreshed 2026-11-30)

| Check | Observed result |
|---|---|
| STS | Account `765761474007`, principal `arn:aws:iam::765761474007:user/adrianpractica`, region `us-east-1` |
| Lightsail | `bakata-dev-2gb` is `running`, bundle `small_3_0`: 2 vCPU, 2 GiB RAM, 60 GB disk, $12/month. This is production and was not changed. |
| Foundation stack | `bakata-research-foundation`, `CREATE_COMPLETE`, 10 resources |
| Stack opt-ins | `EnableFixtureNetwork=false`, `EnableFixturePersistence=false`, `EnableProxyFixture=false`; image digests and managed prefix lists empty |
| ECS (spot check 2026-11-30) | `list-tasks --desired-status RUNNING` returned `[]`; `describe-services` returned `[]`. |
| VPC endpoints (spot check 2026-11-30) | Only `vpce-050ace8b846bcaebf`, S3 Gateway, `available`; no Interface endpoints. |
| ECR | Three foundation repositories, immutable tags, scan-on-push, AES256. Worker repository has no images. |
| S3 evidence bucket | AES256, versioning enabled, all four public-access-block settings enabled; bucket policy denies non-TLS. |
| DynamoDB ledger | `ACTIVE`, on-demand, SSE enabled, deletion protection enabled, PITR `ENABLED` (35-day recovery period). |
| Coordinator Lambda | `Active`, Python 3.12, 5-second timeout, 128 MiB; reserved concurrency is explicitly 0. Its role has only `OwnLogsOnly`, no attached policies. |
| Secrets/KMS | No matching research secrets and no Bakatá KMS aliases returned. |
| Observability | No Bakatá CloudWatch metric alarms returned. Account Budgets currently contains `ai-cv-rag-budget` at $5/month; it is not a research budget. |
| CI / ICO | PR #97 is merged to `main` (`b92d3c3`). PR #103 is open from `openCode` with owner-enabled auto-merge; checks are being rerun after correcting two test/guardrail failures. |

The stack is retained and not cost-free: DynamoDB PITR, S3 versions/objects,
ECR storage, and CloudWatch log ingestion/storage can incur charges. Empty ECR
repositories and the idle Lambda/cluster have no running compute; this does
not establish that the retained data services cost zero. The single S3 Gateway
endpoint has no hourly endpoint charge. No resource was created or deleted
during this audit.

## Architecture and controls already present

- `infra/research-aws/foundation.json` is the dormant CloudFormation foundation.
  It retains the three ECR repositories, private versioned evidence bucket, and
  PITR DynamoDB ledger. It has no provider calls, event schedule, active ECS
  service, or live task launch.
- Worker task-role policy is conditional on persistent fixture enablement and
  partitions access to the fixture store/prefix. The coordinator placeholder
  cannot call `ecs:RunTask`, read secrets, or access evidence/ledger.
- `infra/research-worker/` and `services/intelligence/intelligence/` contain
  the fixture worker, credential gates, local census/history/retention,
  receipts, watchdog state machines, proxy/mTLS, and commercial import code.
  The AWS recipes and known limitations are documented under
  `docs/intelligence-research-*`.
- Docker inputs are digest-pinned in the documented build path. A digest is
  not itself proof of review, provenance, SBOM, or signature.
- The local census and managed-recovery runbooks explicitly prohibit replay of
  uncertain work and require operator reconciliation. These are not evidence
  that the AWS watchdog is deployed or tested.
- The bounded synthetic-test authorization is **USD 10**. The separately
  deployed `bakata-research-image-publisher` stack contains only
  `BakataResearchImagePublisher`, an OIDC role restricted to the `openCode`
  ref of this repository and `PutImage`/layer-upload operations on the three
  existing foundation ECR repositories. It cannot create infrastructure,
  execute ECS tasks, read secrets, access S3/DynamoDB, or query a provider.
  Repository variables contain only repository URIs and that role ARN.

## Persistent TODO and GO/NO-GO matrix

| Item | Status | Remaining work / gate |
|---|---|---|
| AWS-01–04 | Reported validated; not re-executed in this audit | Preserve existing SSM/OIDC/deploy/backup/restore controls; never deploy production from this branch. |
| AWS-05 foundation | **GO for dormant foundation only** | Re-audited read-only on 2026-11-30 in account `765761474007`, `us-east-1`: stack `UPDATE_COMPLETE`, 10 stack resources, all fixture/proxy/persistence parameters false, zero running ECS tasks, and only the pre-existing S3 Gateway endpoint. Storage/IAM/ECR details are recorded below; re-audit before any change. |
| AWS-06 isolated worker | **NO-GO** | The deployed stack contains no task definition; the dormant combined fixture definition in source puts worker, MariaDB and coordinator containers under one task role and shares `/exchange`. The pair controller now accepts only a `worker-isolated` task-definition family and overrides only its `worker` container, so it rejects the previous combined family. A secure target must be a single-container worker task with database and coordinator moved to separate networked tasks; otherwise every sidecar inherits the worker role. The isolated task family, replacement network protocol and trusted per-run package provisioner do not yet exist. The exact-version reader/client remains an offline library and is not wired into the PHP worker image. No worker package IAM policy, secret, task or endpoint is enabled/created. |
| AWS-07 coordinator/watchdog | **NO-GO** | Connect Lambda/ECS/DynamoDB/S3; transactional reservations, exclusion, idempotency, cooldown, deadlines, confirmed stop, SHA-256 receipts and uncertain-state recovery. `watchdog.json` is a candidate, not deployed. RunTask and EventBridge remain disabled. |
| AWS-08 census/import | **PARTIAL / NO-GO for live source** | Local Dropify pagination, checkpointing, deduplication, incremental captures, history and commercial import exist. A new CI rehearsal imports 100,000 fully synthetic catalog rows in 1,000 bounded pages and checks idempotent replay, referential integrity, and pagination. It does not prove provider completeness or transport performance. Displayed/base price is not actual cost. No real Dropi/Dropify query without specific authorization. |
| AWS-09 ICO preparation | **PARTIAL / NO-GO for activation** | ICO-01–07 changes from merged PR #97 are in `main`; synchronize and review on `openCode`. Validate SQLite privacy/persistence/backups, timers, CPU/RAM limits, reconciliation, supervision and admin center. Activate only merged and validated code; no production job/timer activation from this branch. |
| AWS-10 observability/cost | **PARTIAL / NO-GO for alerting** | `bakata-research-synthetic-budget` exists at USD 10/month without notifications, in addition to unrelated `ai-cv-rag-budget` at USD 5/month. No research CloudWatch alarms or Lightsail alarms. Do not add notification destinations without recipient approval. No billing engine. |
| Recovery | **PARTIAL / NO-GO for integrated AWS restore** | Local receipts/recovery exist; verify S3 version/hash restore, pre-migration backup, image digests and health gates. Run full restore with synthetic data in isolation only after spend approval. |
| AWS-11 integrated tests | **NO-GO** | Complete CI and synthetic AWS tests for IAM isolation, credentials, worker, coordinator/watchdog, performance and recovery; publish evidence and final matrix. No live provider credentials. |

## Temporary Fargate fixture evidence (2026-11-29)

The owner approved a maximum synthetic-test budget of USD 10. The `bakata-research-foundation`
stack was temporarily updated with its existing private-network/persistence
options and the reviewed ECR digests. It created no Internet Gateway, NAT,
public IP or ECS service. The route table contained only `local`, S3 gateway
prefix-list and DynamoDB gateway prefix-list routes. The temporary interface
endpoints were ECR API, ECR Docker and CloudWatch Logs.

The first manual task omitted the runtime `BAKATA_RESEARCH_RUN` and
`BAKATA_RESEARCH_UNTIL` overrides required by both the worker and coordinator.
It stopped with worker/coordinator exit 1, database exit 0; the coordinator
failed closed with `Fixture coordinator blocked; reconcile durable ledger. No
automatic retry.` This was an invocation error, not a retryable execution.

The corrected one-shot task (`e0b945916dcf44bda21bef2beb828d58`) supplied a
new fixture run ID and a ten-minute maximum deadline through explicit worker
and coordinator overrides. Its final observation was:

| Container | Exit | Final status |
|---|---:|---|
| database | 0 | STOPPED |
| worker | 0 | STOPPED |
| coordinator | 0 | STOPPED |

It persisted two fixture pages only. DynamoDB records include
`RUN#fixture-fargate-20261129200449` and pages `0001`/`0002`; evidence objects
are versioned beneath `fixture-research/v1/7/fixture-fargate-20261129200449/`.
For page 0001, S3 version `mIl10vLmEgoFFFuNY9LERCeY1gt_DElO` and DynamoDB
both record SHA-256
`ed707ff33fb8fb365c81da83c2895b9e6ec9173c51dbb0504b706b11da96a63c`.
The flow made no provider query and did not import/publish commercial data.

After confirming `desiredStatus=STOPPED`, `lastStatus=STOPPED` and zero
running tasks, the stack was returned to all three opt-ins `false`. The
temporary VPC/subnets/security groups and Interface endpoints were deleted.
The only endpoint later listed was the pre-existing S3 Gateway
`vpce-050ace8b846bcaebf`; retained ECR images, evidence bucket, ledger and
logs remain subject to storage/PITR/log costs.

## Current image and budget inventory

| Resource | Verified digest / setting |
|---|---|
| Fixture worker ECR | `sha256:accc8de9f5d8b15c6a5fae79c032b9ebb334350d4196a7c2c7d9c92bc9303da8` |
| Fixture MariaDB ECR | `sha256:e8adf582fc78c68ec9e27563077cd50d9860358078be2af3c1d8ea12ba6ed9af` |
| Fixture coordinator ECR | `sha256:1b33184958b8c191325c16f8d8d0343024c38b4ed05c6e076422312ce1a0e066` |
| AWS proxy ECR | Not published; `proxy-aws.Dockerfile` remains a candidate |
| Proxy publication | OIDC role template now has an opt-in permission limited to the deterministic proxy repository; manual workflow remains gated by `SYNTHETIC`. Not deployed or used. |
| Budget | `bakata-research-synthetic-budget`, USD 10/month, `us-east-1`, no subscriber by owner decision |

## Read-only AWS foundation audit (2026-11-30, `us-east-1`)

Verified via STS as account `765761474007`. `bakata-research-foundation` is
`UPDATE_COMPLETE`; `list-stack-resources` returned 10 resources. Parameters
`EnableFixtureNetwork`, `EnableFixturePersistence` and `EnableProxyFixture` are
all `false`. ECS `list-tasks --desired-status RUNNING` returned `taskArns: []`.
The only VPC endpoint is the existing S3 Gateway endpoint
`vpce-050ace8b846bcaebf` (`available`); no paid interface endpoints were found.

| Area | Observed configuration / evidence |
|---|---|
| DynamoDB | `bakata-research-foundation-CaptureLedger-1LBBQ6HVLFOF7` ACTIVE; SSE KMS enabled with AWS-managed key `ee52b6c7-de88-4655-82e3-7cf623074888`; PITR ENABLED, 35-day recovery window; deletion protection is declared in the deployed template. |
| S3 evidence bucket | `bakata-research-foundation-evidencebucket-dybqiq8jdlts`; SSE-S3 AES256; versioning enabled; all four public-access-block settings true; bucket policy reports not public; only lifecycle rule aborts incomplete multipart uploads after 7 days (no evidence expiry configured). |
| ECR | Three retained repositories; AES256 encryption, immutable tags and scan-on-push enabled. Worker digest `sha256:accc8de9…9303da8`; coordinator has two digests including `sha256:1b331849…1a0e066`; MariaDB `sha256:e8adf582…ed9af`. `describe-images` returned null scan status for current stored manifests; do not infer successful vulnerability scans from repository configuration alone. |
| Lambda | `bakata-research-foundation-coordinator` Active, Python 3.12, 5-second timeout, 128 MiB, `ReservedConcurrentExecutions=0` (no invocation capacity). Role has only inline `OwnLogsOnly`; no attached managed policies. The stack's deployed inline function is the disabled stub. |
| IAM / KMS | Only the foundation Lambda role exists among roles matching the stack prefix. No worker package secret-reader/KMS policy or task role is deployed because the opt-in task definitions are absent. DynamoDB's AWS-managed key is enabled; no customer-managed worker-package key was observed. |
| Budget | `bakata-research-synthetic-budget` USD 10/month, no notification subscribers. |

The dormant combined task definition in the repository is **not** deployed
(the live stack contains no task-definition resource). Its worker and
coordinator containers share both `FixtureTaskRole` and the local `/exchange`
volume. Removed the inert `EnableWorkerPackageBinding`/worker-selector
parameters and coordinator environment placeholders from `foundation.json`:
they implied a deployable binding but no safe role boundary existed. The pair
controller and watchdog now require the future `worker-isolated` task family
and the controller overrides only the `worker` container; the legacy
`persistent-fixture` definition is rejected. Before persisting the worker
launch claim, the controller now calls `DescribeTaskDefinition` and checks the
exact worker task/execution role ARNs, ACTIVE Fargate/awsvpc settings, exactly
one essential non-privileged `worker` container and a foundation ECR image
addressed by digest; the policy permits description only of the reviewed
worker definition. A negative regression proves a worker-plus-coordinator
sidecar definition is rejected before a worker launch claim. This still does
not implement the new network protocol or exact per-run package provisioning.
Database and coordinator must not share that worker task role.
The standalone exact-version bootstrap library is retained for future
integration; no IAM grant or runtime wiring is claimed.

## Proxy-network prerequisite (not deployed)

The dormant foundation now expresses the private Secrets Manager interface
endpoint needed by the separate proxy task when `EnableProxyFixture=true`.
The worker base security group no longer has a `0.0.0.0/0` egress rule: its
only TCP egress is port 443 to the private endpoint security group. The
endpoint's worker ingress is a separate security-group-ingress resource to
avoid a CloudFormation circular dependency. `aws cloudformation
validate-template` accepted this revision.

This is only a network prerequisite. It does **not** make AWS-06 GO: the
separate proxy needs a proven secret-bootstrap runtime that calls
`GetSecretValue` with both exact `VersionId` and `VersionStage=AWSCURRENT`,
plus an independently delivered worker mTLS client bundle. ECS native secret
injection remains rejected for the pinned supplier-credential contract.

`intelligence.research_proxy_bootstrap` now defines the offline bootstrap
boundary. It accepts only a proxy-role fixture binding, performs one injected
reader call through the existing exact-version/current-stage contract, and
materializes the resulting mTLS package without returning or logging secret
bytes. The new regression covers role rejection, one-read failure and
exception redaction. It remains a pure, dependency-injected boundary: no AWS
SDK, secret creation or task runtime is implied by this implementation.

`intelligence.research_proxy_aws_bootstrap` is the candidate AWS-client adapter
unit. It validates the `us-east-1` fixture ARN/account/run/role binding and,
through an injected boto3-compatible client, calls `GetSecretValue` once with
both selectors. It compares the returned ARN, version and `AWSCURRENT` stage
before forwarding the bounded UTF-8 package to the same materializer. This
unit has an ECS entrypoint but is not deployable until a writable-once, sealed
proxy package volume and independent worker delivery mechanism are reviewed
and proven.

The adapter now has a guarded process entrypoint and a distinct candidate
`proxy-aws.Dockerfile`. The SDK client is regional with connect/read timeouts
and `total_max_attempts=1`; the entrypoint reads only non-secret bindings from
the environment, materializes into a caller-provided private writable mount,
then starts the fixture-only proxy. `proxy-task.json` now models a separate
proxy package task role with exact `GetSecretValue` version/stage conditions,
an exact KMS key and secret-version encryption context, expiry, non-root
runtime, read-only root filesystem and a 16-MiB memory-backed PKI tmpfs. The task and
repository remain opt-in and require digest plus every package binding.

Both ECS role trust policies now include `aws:SourceAccount` and an
account/region-scoped ECS `aws:SourceArn`; offline mutation tests reject a
missing confused-deputy condition. The pair-controller `iam:PassRole` allowlist
also includes the proxy package-reader task role separately from its execution
role; the controller must not be enabled unless both exact role ARNs are
reviewed. The PKI destination uses Fargate Linux `tmpfs`, [announced by AWS on
2026-01-06](https://aws.amazon.com/about-aws/whats-new/2026/01/amazon-ecs-tmpfs-mounts-aws-fargate-managed-instances/),
at `/run/bakata-proxy-pki` with
`uid=65534,gid=65534,mode=0700`, plus `noexec`, `nosuid`, and `nodev`; there is
no bind volume or persistent private-key storage. This remains a candidate,
not a deployed or proven runtime: CI must validate the schema and a future
bounded Fargate test must confirm actual mount ownership/mode, one-time
materialization and cleanup. Before registration/launch, also validate the
external KMS key policy authorizes only this role. Do not create the synthetic
secret/key or enable paid endpoints as part of static validation.

An initial worker-side library now independently binds only a
`.../worker-<suffix>` secret ARN, requires a `role=worker` descriptor, requests
the exact `VersionId` together with `AWSCURRENT` once, and materializes through
the existing sealed-package validator. Its mTLS client validates the proxy
hostname/CA and exact proxy leaf DER pin, and closes the connection on pin
failure. Offline regression tests cover role/ARN separation, selector use,
fail-closed response handling, and pin rejection. The dormant foundation has
disabled-by-default package-binding parameters, but **does not attach worker
package permissions to the current ECS task role**. The combined persistent
task definition runs worker and coordinator containers under one task role,
and ECS shares those credentials across containers. An IAM policy there would
expose the worker package to the coordinator, so that unsafe policy and
entrypoint integration were removed. The exact-version reader/client remains
an offline library only. The pair-controller currently accepts only a role in
its invocation and places only run/deadline in task overrides; safe activation
requires a distinct worker-only task definition and role (or another
independently enforced credential boundary), trusted per-run binding, a
controller-supplied private proxy address, cross-role denial, and real Linux
handshake tests. Do not enable the parameters or launch until those
prerequisites pass.

Hosted CI evidence:

| Control | Result |
|---|---|
| Proxy bootstrap exact-pin/redaction regression | Passed in [credential validation run 46335671030](https://github.com/donardi-1997/bakata/actions/runs/46335671030) |
| Separate UID mTLS proxy/probe rehearsal on an internal Docker network | Passed in [local-lab run 46335868704](https://github.com/donardi-1997/bakata/actions/runs/46335868704) |
| AWS proxy adapter, exact selectors, bounded SDK retries, proxy task IAM, and confused-deputy offline checks | Passed on `be91088` in [AWS foundation validation run 46340064931](https://github.com/donardi-1997/bakata/actions/runs/46340064931) and [credential validation run 46340065641](https://github.com/donardi-1997/bakata/actions/runs/46340065641), including CloudFormation lint. |
| Credential-delivery workflow and Linux synthetic mTLS separation tests | Passed on `be91088` in [credential-delivery run 46340065101](https://github.com/donardi-1997/bakata/actions/runs/46340065101). |
| Worker exact-version reader and mTLS client library | Offline regression suite passed in [credential validation run 46340065641](https://github.com/donardi-1997/bakata/actions/runs/46340065641). Worker task IAM/entrypoint and AWS delivery remain NO-GO. |
| Latest dormant-foundation, template, readiness and credential-delivery checks | Passed on `a03d49a` in [AWS foundation run 46344055682](https://github.com/donardi-1997/bakata/actions/runs/46344055682), [credential-delivery run 46344055816](https://github.com/donardi-1997/bakata/actions/runs/46344055816) and [readiness run 46344055713](https://github.com/donardi-1997/bakata/actions/runs/46344055713). The former validates the existing combined fixture only; it is not an AWS worker handshake. |

The local lab has no AWS credentials, provider token, public port or provider
connection; its proxy uses the existing loopback synthetic response. It proves
the separate-package mTLS contract, not target-AWS secret delivery.

## Cost envelope and approval boundaries

- Known fixed baseline: Lightsail `bakata-dev-2gb` $12/month, already active
  for production and not incremental research spend.
- Dormant research stack: no running Fargate task and no Interface endpoints
  observed. Variable data charges still apply to DynamoDB PITR/storage,
  S3/versioned evidence, ECR image storage and CloudWatch logs.
- Proposed private-network experiment: three Interface endpoints (ECR API,
  ECR Docker, Logs) have hourly/AZ charges even while idle, in addition to
  Fargate runtime, image/log/evidence storage and DynamoDB requests/PITR. The
  worker plus proxy can require two simultaneous tasks. This document does
  **not** treat the historical estimate as a quote; fetch current `us-east-1`
  rates and estimate duration/cleanup before requesting a hard spend cap.
- Indicative `us-east-1` planning math (USD, rates checked 2026-11-30; not a
  quote): AWS publishes Linux/x86 Fargate at `$0.04048/vCPU-hour` and
  `$0.004445/GiB-hour`; the current one-vCPU/two-GiB fixture task is about
  `$0.04937/hour`, and the 0.25-vCPU/0.5-GiB proxy is about
  `$0.01234/hour`. A simultaneous pair is approximately `$0.06171/hour`
  (`$0.0103` for ten minutes), before image-pull time rounding, logs, S3,
  DynamoDB, secrets, KMS, and data.
- Each interface endpoint bills per endpoint ENI/AZ-hour even without traffic.
  Using the published `$0.01/endpoint-AZ-hour` planning rate, the 3 historical
  endpoints cost `$0.03/hour` or `$21.90` per 730-hour month in one AZ; adding
  the required Secrets Manager endpoint makes that `$0.04/hour` / `$29.20 per
  month`. A temporary creation/deletion consumes at least one partial
  endpoint-hour per endpoint. S3/DynamoDB Gateway endpoints have no endpoint
  hourly fee. Endpoint data processing is separately priced.
- Conditional new secret/key planning allowance: roughly `$0.40/secret-month`
  for Secrets Manager and `$1/customer-managed KMS key-month`, plus request
  charges; avoid creating these until volume and task lifecycle are proven.
  Retaining them after a short experiment can cost more than the Fargate work.
  Secret deletion has a recovery window (normally at least seven days unless
  force deletion is chosen, which is not approved); KMS key deletion also has a
  7–30-day waiting period. Include retained/deletion-pending time in any
  approval estimate and do not force-delete secrets or keys.
- Thus an illustrative one-hour two-task test, four interface endpoints
  created/deleted within the hour, plus a month of one secret and one CMK is
  roughly `$1.50` before logs, storage, API/data processing and taxes. A
  ten-hour endpoint window instead makes this roughly `$2.42`. These are
  simple list-rate estimates, not an authorization or guarantee that all
  spend fits the USD 10 test ceiling.
- Public list-price references: [AWS Fargate pricing](https://aws.amazon.com/fargate/pricing/),
  [AWS PrivateLink pricing](https://aws.amazon.com/privatelink/pricing/),
  [Secrets Manager pricing](https://aws.amazon.com/secrets-manager/pricing/),
  [KMS pricing](https://aws.amazon.com/kms/pricing/), and
  [S3/DynamoDB gateway endpoint pricing](https://docs.aws.amazon.com/vpc/latest/privatelink/gateway-endpoints.html).
- No NAT Gateway, EC2, RDS, permanent Interface endpoint, task run, secret
  creation, additional budget, alarm destination, or provider request is
  authorized by this checklist. The existing USD 10 test budget has no
  notification subscriber.
  Ask for explicit cost cap/window and alert recipients before any action that
  could create incremental spend or external effects.
- Temporary resources must be checked for stopped tasks and removed after a
  run only when the reviewed cleanup plan is confirmed. Keep retained evidence
  and document its ongoing cost; do not empty/delete retained resources by
  default.

## Validation record and next actions

1. `aws sts get-caller-identity --region us-east-1` succeeded for the account
   and principal listed above.
2. `aws cloudformation describe-stacks` and `describe-stack-resources` showed
   `CREATE_COMPLETE` and the ten baseline resources.
3. Read-only ECS, endpoint, ECR, S3, DynamoDB, Lambda, IAM, Secrets Manager,
   KMS, CloudWatch and Budgets queries produced the inventory above.
4. `openCode` was fast-forwarded from the previously reviewed head to
   `origin/main` (`b92d3c3`, merge of PR #97); no changes from that PR were
   cherry-picked or rewritten.
5. Local Python, Docker and `cfn-lint` executables are unavailable in the
   current Windows environment; local test execution is therefore blocked.
   CI is the supported validation path. The Foundation checks workflow for
   `b92d3c3` was `in_progress` when checked; earlier `openCode` run
   `46309456011` completed successfully on `3b3b72f`.
6. Manual CI run [`46327135786`](https://github.com/donardi-1997/bakata/actions/runs/46327135786)
   passed all offline AWS checks: dormant-foundation invariants, proxy task and
   digest-pin contract, real Linux identity/synthetic PKI delivery, and
   `cfn-lint` schemas for `us-east-1`. It made no AWS API changes.
7. Manual CI run [`46327138686`](https://github.com/donardi-1997/bakata/actions/runs/46327138686)
   passed the isolated 10k/50k/100k synthetic history matrix. The downloaded
   100k artifact recorded three 100,000-row rounds, 105,000 unique product
   IDs, 310,000 events, 233,476,096-byte SQLite state, peak RSS 108,728 KiB,
   42,868–65,963 import rows/s, `provider_queries: 0`, and
   `capture_verified: false`. It used a fresh temporary database and is not
   capture evidence or a claim of external-catalog completeness.
8. Manual CI run [`46327299621`](https://github.com/donardi-1997/bakata/actions/runs/46327299621)
   passed the isolated 10k/50k/100k five-round retention matrix. Its 100k
   artifact verified that the source remained unchanged, with 520,000 events
   before compaction, 154,286 removed, 365,714 retained, a 30.275% reduction
   in the copied SQLite database (388,722,688 to 271,036,416 bytes), 16.335331
   seconds compaction time, `provider_queries: 0`, and
   `capture_verified: false`. This validates a disposable local copy only; it
    is not an S3 restore test or a provider capture.
9. A new synthetic catalog scale rehearsal (`scripts/benchmark-dropify-catalog.py`)
   now imports 100,000 fixture products across 1,000 pages and checks replay,
   foreign keys and bounded pagination. It emits `provider_queries: 0` and
   `capture_verified: false`; hosted CI run is pending for commit `de556ef`.

Next safe steps: complete proxy ECR publication through restricted OIDC;
implement and test independently delivered worker mTLS material; prove safe
Fargate volume ownership/sealing; finish AWS pair controller/watchdog and
recovery validations; obtain owner approval for a bounded AWS spend window
before any billable integration test; keep the research stack dormant until
each GO gate has evidence.

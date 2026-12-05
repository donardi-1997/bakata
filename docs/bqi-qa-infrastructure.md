# BQI — Bakatá QA Infrastructure

> **Alcance:** esta es una propuesta histórica de una segunda pila BQI EC2
> (`bakata-bqi-qa`), no la descripción del Lightsail QA que actualmente existe.
> La consulta de solo lectura del 2026-12-05 confirmó que el stack
> `bakata-bqi-qa` no está provisionado. No ejecutar sus workflows para sustituir
> QA, no crear infraestructura para este plan y no reutilizar sus roles para
> producción. La política operativa actual está en
> [`qa-production-promotion.md`](qa-production-promotion.md).

See [`bqi-approval-evidence.md`](bqi-approval-evidence.md) for the consolidated
security evidence, BSS coordination, explicit blockers, approval inputs, and
rollback boundaries.

**Decision: NO-GO to provision or start.** This change prepares an independently
scoped, reproducible QA stack. It has not called AWS, modified Spaceship DNS,
retrieved secrets, deployed a stack, started an instance, or touched the
production Lightsail store. The workflows require explicit dispatch phrases,
GitHub environments, QA-only OIDC roles, and an account allowlist; absent
configuration they fail closed. Do not configure the approval environments or
roles until the owners approve the gates below.

## Isolation boundaries

- Separate `bakata-qa` VPC (`10.91.0.0/16`), public `/24` subnet, route table,
  internet gateway, security group, instance role, backup bucket, SSM documents,
  Lambda watchdog, EventBridge schedule, and cost alerts. No reference or route
  to the Lightsail instance or production VPC/database.
- `t3a.small` x86, 2 vCPU/2 GiB, CPU credits `standard`, Ubuntu 24.04 amd64 AMI
  supplied by full immutable AMI ID, required IMDSv2, encrypted 30 GiB gp3.
  Public IPv4 is dynamic; no Elastic IP. EBS survives stop/start and is removed
  on exceptional stack deletion.
- No NAT Gateway, RDS, ECS, or load balancer. Public SG ingress is restricted
  to 80 (ACME HTTP-01/redirect) and 443 (Nginx); no SSH or database ports.
  Nginx requires Basic Auth, emits `noindex`, applies request/connection limits,
  minimizes access-log fields, and denies webhook routes by default. WordPress
  and MariaDB bind only to an internal Docker network; only a one-shot opt-in
  WP-CLI bootstrap container gets outbound networking.
- QA has unique Docker volumes, synthetic-only SSM SecureString parameters,
  and a private, versioned SSE-S3 backup bucket with public access blocked.
  WordPress runs `WP_ENVIRONMENT_TYPE=staging`, a visible QA banner, and
  `DISALLOW_FILE_MODS`; runtime payment gateways are disabled. The initial
  active plugins are constrained to WooCommerce and Bakatá Core.
- The CloudFormation monthly budget is fixed at USD 50, with notifications
  above USD 40 and USD 50. These notices are not a hard spend cap; owner approval
  sets the operating ceiling, and operators must stop QA/review spend at USD 50.
  A five-minute EventBridge/Lambda watchdog requests a
  *custom* SSM safe-stop, which takes and verifies a backup, checks the shared
  operation lock, and powers off. It does not grant generic SSM RunShellScript
  or directly stop a host when a backup/command is uncertain. If SSM is
  unreachable, the watchdog alerts but cannot guarantee a clean stop; investigate
  before using QA and do not describe the TTL as an AWS hard limit.

## DNS and TLS

There is no Spaceship API token or approved API contract in this repository.
`qa-start.yml` therefore never writes DNS. The minimal manual alternative is:

1. Dispatch `qa-start.yml` from `main`. It starts/resumes only the instance in
   the fixed QA stack, sets a 1–4 hour expiry tag, and prints its dynamic IPv4.
2. In the authorized Spaceship DNS panel, update **only** the `A` record
   `qa.bakata.store` to that exact address (a short TTL such as 60–300 seconds
   is recommended). Do not edit apex, `www`, `dev`, MX, TXT, or other records.
3. Re-dispatch `qa-start.yml` with the same CI-verified SHA. It checks DNS is
   exactly one matching IPv4 before bootstrapping/issuing Let's Encrypt. It
   checks the certificate/HTTPS endpoint is private (`401`) and noindex.
4. On each later start, the dynamic public IPv4 may change; repeat steps 1–3.

`scripts/bqi-check-dns.py` is read-only and refuses missing, stale, multiple,
or unexpected A answers. The HTTP virtual host serves only ACME challenges and
redirects; it does not expose WordPress before TLS. Certificate renewal is
installed as a systemd timer with an Nginx reload hook. No DNS or TLS operation
has been executed.

## Workflows and authorization model

| Workflow | Purpose | Gate |
|---|---|---|
| `qa-provision.yml` | Create/update the fixed QA CloudFormation stack | `bqi-qa-provision` reviewer environment, exact dispatch phrase, main, immutable Ubuntu AMI, verified recipient, QA role/account match |
| `qa-start.yml` | Start, TTL-tag, verify manual DNS, bootstrap a CI-passed SHA, verify TLS | `bqi-qa-start`, 1–4 hour TTL, SHA on main with Foundation + catalog CI success |
| `qa-deploy.yml` | Back up, deploy a full SHA on main after both CI workflows pass, health-check and restore on failure | `bqi-qa-deploy` reviewer environment and QA-only SSM role |
| `qa-backup.yml` | Consistent local/S3 backup and downloaded checksum/restore-integrity verification | `bqi-qa-backup` reviewer environment and fixed QA SSM document |
| `qa-stop.yml` | Safe-stop document; backup, lock, stop containers, power off | `bqi-qa-stop` reviewer environment and reconciliation confirmation |
| `qa-destroy.yml` | Exceptional stack deletion after stop; retain the backup bucket | `bqi-qa-destroy` reviewer environment, exact confirmation, stopped instance |

All are manual-only, main-only, serialized under one non-cancelling lifecycle
lock, use immutable-pinned AWS credentials action and OIDC (no static access
keys), and verify the configured AWS account. OIDC role ARN variables are
deliberately unset by this PR. The corresponding GitHub environments must be
created with named human reviewers and deployment branch restricted to `main`;
environment names alone are not approval protection. IAM trust subjects must
use the immutable repository identity and exact environment subject. Do not
reuse the development deploy role or grant these roles production/Lightsail,
IAM administration, arbitrary SSM commands, or broad account access.

The provision role needs a separately reviewed CloudFormation execution role
and restricted `iam:PassRole`; role policies are not generated/deployed by this
PR. This is an explicit IAM least-privilege review gate, not permission to use
an administrator role. Start/deploy/backup/stop roles need only describe the
fixed stack and target its instance plus the exact `BQI-QA-*` SSM documents.
Destroy is separate and exceptional. Add only the action/resource pairs needed
after IAM policy simulation and CloudTrail review.

## Bootstrap, operations, and recovery

`scripts/bqi-bootstrap-host.sh` verifies Ubuntu 24.04 amd64 and the stack identity,
switches the fresh host to the pinned Ubuntu archive snapshot dated
`20261202T000000Z`, installs Docker/Compose, Nginx, Certbot, UFW, AWS CLI and
backup dependencies from that snapshot, configures 2 GiB swap (swappiness 10),
and disables SSH. It creates QA-only generated credentials once in the
`/bqi/qa/*` SecureString namespace and a root-only `/etc/bqi/qa.env`, then
completes DNS-gated TLS and clean WordPress/WooCommerce bootstrap. Record
installed apt and SSM Agent versions; patch by reviewing and advancing the
snapshot/AMI as a change, not by silently using mutable `latest`.

`scripts/bqi-qa-backup.sh` uses the same nonblocking lock as deploy/stop,
reuses the existing consistent Compose snapshot, excludes `.env` and secrets,
hashes and verifies the archive, uploads the manifest last to the QA-only S3
prefix, downloads it again, verifies SHA-256 and archive integrity. S3 retains
current versions 30 days and noncurrent versions 7 days; local copies are
root-only and retained 7 days. `scripts/bqi-qa-deploy.sh` takes this verified
backup before changing code. On deploy/health failure it checks out the
previous commit and restores the database and files from that snapshot; if
restore/health-check fails it stops, leaves evidence intact, and requires an
operator. It never performs a production rollback.

Recovery is limited to the fixed QA bucket/prefix and the QA database and named
volumes. A future restore drill must download into a new isolated QA project,
verify the manifest before extracting/importing, verify staging mode and
health, and prove negative cross-environment restore rejection. Do not use a
production backup as a test fixture.

## BQA / BPG and payment-test contract

The reviewed `main` tree has no component named **BQA Mode** or **BPG**. This
PR supplies only an infrastructure QA banner/runtime contract and does not
claim to integrate either subsystem. The QA MU-plugin is not a payment adapter.

No Mercado Pago plugin, token, sandbox account, webhook, refund, campaign,
message, provider dispatch, or real payment is enabled. The earlier repository
audit found the locally examined Mercado Pago WooCommerce 8.11.0 package had
published compatibility only through WooCommerce 11.0.1, while this pinned QA
fixture uses WooCommerce 11.3.1. Do not install it until a currently supported
official version, official sandbox instructions, seller/buyer sandbox
identities, and webhook signature behavior are reviewed. Keep both sandbox
checkout options and live payment gateways disabled by default.

Before adding any test-only BQA/BPG adapter, specify and test: Checkout Pro
redirect/return, HPOS CRUD and Blocks checkout, amount/currency COP and
idempotent order correlation, signed/replayed/out-of-order webhook handling,
refund/cancellation, and provider-vs-WooCommerce reconciliation. Permit only
exact sandbox endpoints and signed callback routes; the current Nginx deny
rule intentionally makes every webhook unavailable. No provider credentials
or fake production traffic belong in CI. Synthetic metrics must use a separate
namespace and never be combined with production analytics.

## BQI roadmap and status

| Gate | Offline implementation | Status / evidence still required |
|---|---|---|
| BQI-01 Architecture | `infra/bqi/qa-stack.json`: isolated VPC/subnet/SG, public IPv4, `t3a.small`, encrypted gp3, IMDSv2, CPU Standard, budget and external watchdog. | **Partial.** No stack created or AWS template API validation. AMI ID and cost approval required. |
| BQI-02 Security | No SSH; private roles/bucket/SSM namespace; runtime egress isolation, Basic Auth, rate limits/noindex, no production references. | **NO-GO.** OIDC role policies, GitHub environment reviewers and exact IAM simulation/CloudTrail review are not configured. |
| BQI-03 Bootstrap | SHA-verified SSM bootstrap, pinned image digests, dated Ubuntu snapshot, idempotent swap/firewall/Compose setup, staging banner. | **Partial.** No host run; Ubuntu snapshot/AMI/SSM agent compatibility, security review, and bootstrap verification remain. |
| BQI-04 DNS/TLS | Read-only exact A verifier, only `qa.bakata.store`, HTTP-01 and renewal hook. | **Manual DNS fallback.** Spaceship API authorization/credential absent; no DNS/TLS changes made. |
| BQI-05 CI/CD | Six separate manual workflows with main/SHA/CI/account/phrase/environment gates and lifecycle concurrency. | **Partial.** OIDC roles and protected GitHub environments require owner/admin provisioning and review. |
| BQI-06 Costs | 1–4 hour expiry, five-minute external-to-host watchdog, USD 40/50 notices, no EIP, stop retains EBS. | **NO-GO.** Watchdog has not run; budgets are alerts, not hard caps. Need alert recipient confirmation and cost measurement. |
| BQI-07 Recovery | QA-only S3 versioning/encryption/retention, integrity-verified backup, deploy rollback and safe-stop scripts. | **Partial.** No S3 resources or restore drill; test recovery in disposable QA only. |
| BQI-08 BQA/BPG | Banner and safe runtime; payment/provider effects disabled; webhook route denied. | **Contract prepared only.** BQA/BPG absent, supported Mercado Pago plugin and test account not approved. |
| BQI-09 Validation | Offline mutation tests, Compose config, shell/PHP/JSON checks and separate cfn-lint CI. | **CI pending.** cfn-lint and GitHub Actions must pass for the PR SHA; no AWS live validation. |

### Cost model (estimate, not a quote)

The owner has set an operating ceiling of USD 50/month. AWS Budgets notifications
cannot guarantee enforcement. A read-only AWS Price List API lookup (2026-12-02)
returned `t3a.small` Linux On-Demand at `$0.0188/hour` and single-AZ gp3 at
`$0.08/GB-month` in `us-east-1`; AWS VPC pricing lists public IPv4 at
`$0.005/address-hour`. A 30-day, 720-hour month gives the following known
components, before unknown/variable charges:

| Scenario | EC2 compute | Public IPv4 | Retained 30 GiB gp3 | Known subtotal |
|---|---:|---:|---:|---:|
| Instance stopped all month | $0.00 | $0.00 while stopped | $2.40 | **$2.40** |
| Running 4 h/day (120 h/month) | $2.26 | $0.60 | $2.40 | **$5.26** |
| Running 24×7 (720 h/month) | $13.54 | $3.60 | $2.40 | **$19.54** |

Stopped EC2 releases its dynamic public IPv4, but does not release the root
volume. These subtotals are a **lower-bound list-price model**, not a quote or
complete monthly estimate. They exclude S3 backup versions/requests, snapshots,
data transfer, watchdog Lambda/EventBridge/CloudWatch/SNS usage, taxes, account
discounts/credits, and any over-baseline CPU charges. No Free Tier is assumed.
The budget notifications do not stop resources automatically. Preparation
cost was USD 0; no billable resources were created.

Compute/IPv4 approximate as:

`monthly running hours × current us-east-1 On-Demand t3a.small hourly rate`
`+ 30 GiB × current us-east-1 gp3 GB-month rate`
`+ public IPv4 running hours × current IPv4 hourly rate`
`+ measured S3 versions, requests, snapshots, Lambda/EventBridge/SNS`.

Before activation, refresh list prices, get owner acceptance of the scenario,
and inspect billing after an approved trial. Review at USD 40 and stop or obtain
renewed approval before exceeding USD 50.

## Activation order after all approvals

Do not run these workflows now. First complete IAM review, environment
reviewers, AMI review, cost recipient, security approval for the database image,
and explicit owner spending approval. Then:

1. Merge this PR only after its CI and owner review; create reviewer-protected
   GitHub environments and configure QA-only roles/account variables.
2. Manually dispatch `qa-provision.yml` on `main` with authorization
   `CREATE BQI QA`, approved Ubuntu 24.04 amd64 AMI ID, and approved budget
   alert recipient. This is the first resource-creating command.
3. Dispatch `qa-start.yml` with `START BQI QA`, TTL 1–4, and a full SHA with
   successful Foundation + catalog CI. Update only `qa.bakata.store` A in
   Spaceship to the printed dynamic IP; re-dispatch to pass the verifier and
   finish bootstrap/TLS.
4. Deploy later CI-approved SHAs with `qa-deploy.yml`; verify synthetic QA
   checkout only. Back up with `qa-backup.yml`; stop with
   `STOP BQI QA after pending QA work has been reconciled`.
5. Use `qa-destroy.yml` only after safe-stop and explicit backup-retention
   decision; S3 bucket is retained intentionally and must be cost-reviewed.

Do not use `aws cloudformation deploy` manually, alter DNS outside the single
QA A record, or enable production/development workflows as an alternative.

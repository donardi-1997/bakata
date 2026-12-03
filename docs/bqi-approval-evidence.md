# BQI approval evidence and activation gates

**Status: NO-GO.** This is a review packet, not an authorization to apply IAM,
configure protected GitHub environments, create AWS resources, or publish DNS.
Preparation used no paid AWS resources. Evidence below is dated 2026-12-02.

## Coordinated scope

- BQI remains in PR [#147](https://github.com/donardi-1997/bakata/pull/147).
- BSS-05–10 is [PR #149](https://github.com/donardi-1997/bakata/pull/149).
  Its `scripts/aws-security-preflight.py` and proposed SSO permission sets are
  account-wide security work; do not copy those permission sets into BQI or
  grant them to GitHub. BQI's separate OIDC workflow roles are scoped in
  `infra/bqi/workflow-iam-policy-matrix.md`.
- `scripts/bqi-security-preflight.py` invokes that BSS helper when it is
  present (or validates a saved report offline), then checks BQI's explicit
  `us-east-1` and Identity Center's `us-east-2` gates. It does not duplicate
  the inventory calls. Until PR #149 is integrated, supply the helper path:
  `python scripts/bqi-security-preflight.py --profile bakata --bss-preflight <path-to-aws-security-preflight.py>`.
- The IAM matrix was reconciled against the actual workflow CLI operations:
  it now includes `sts:GetCallerIdentity` on every workflow, EC2 describe for
  the stop/destroy waiters, and CloudFormation change-set operations for
  provision. The matrix is still an action/resource boundary checklist, **not**
  exact deployable policies. Destructive delete's stopped-instance check is a
  workflow gate, not an IAM-enforceable condition.
- `scripts/render-bqi-iam-proposal.py` generates
  `infra/bqi/oidc-role-proposal.json` deterministically: six exact immutable
  GitHub OIDC subjects/environments plus per-role inline policy proposals.
  `python scripts/render-bqi-iam-proposal.py --output infra/bqi/oidc-role-proposal.json`
  is safe and idempotent. No IAM API is called. The generated proposal has no
  approved permission-boundary ARN, and deliberately does **not** include the
  distinct CloudFormation execution-role policy; therefore it is not an
  activation-ready IAM package.
- To support narrow CloudFormation permissions, `qa-stack.json` now sets stable
  `/bqi/qa/` names and paths for the EC2 role, watchdog role, and EC2 instance
  profile. The exact role ARNs and distinct `iam:PassedToService` values are
  recorded in `workflow-iam-policy-matrix.md`; this avoids granting
  `iam:PassRole` on a path wildcard.
- `scripts/render-bqi-cfn-execution-review.py` generates
  `infra/bqi/cfn-execution-role-review.json` from the 25 template resources.
  It is explicitly an inventory, not an IAM policy: candidate actions and
  resource scopes remain unverified. The offline contract rejects stale
  inventories, missing/extra resources, wildcard actions, and any `PassRole`
  target other than the exact QA EC2/Lambda roles.
- The execution-role policy is **still blocked**, not ready to attach: no
  reviewed Ubuntu AMI is selected; actual provider calls, replacement and
  rollback cannot be observed under the USD 0/no-provisioning constraint; and
  no approved permissions-boundary ARN is known. Do not convert the candidate
  inventory into an attached policy without those reviews and simulations.
- The execution-role trust also has an unresolved condition: AWS's
  [CloudFormation service-role guide](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/using-iam-servicerole.html)
  documents `cloudformation.amazonaws.com` as the service principal. AWS's
  [`aws:SourceArn`/`aws:SourceAccount` examples](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/cross-service-confused-deputy-prevention.html)
  are for registry extensions; the [StackSets guide](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stacksets-prereqs-self-managed.html)
  documents StackSet ARNs. The candidate `bakata-bqi-qa` stack ARN condition
  in the inventory is therefore explicitly **unverified** for normal
  CreateChangeSet/ExecuteChangeSet service-role assumption. Do not attach it
  or silently fall back to a broad trust; establish the actual request context
  through authoritative AWS guidance or approved non-production validation.
- The CloudFormation execution role's two `iam:PassRole` edges are separately
  constrained in `scripts/simulate-bqi-cfn-passrole.py`: exact
  `/bqi/qa/` instance role to `ec2.amazonaws.com` and watchdog role to
  `lambda.amazonaws.com`. AWS IAM documents [exact-role `iam:PassRole`
  scoping](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_use_switch-role-ec2.html)
  and the [`iam:PassedToService` condition key](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_iam-condition-keys.md).
  Six scenarios (the two intended allows,
  swapped services, a production-role negative, and an attempt to pass the
  instance role back to CloudFormation) are covered offline. The script can
  optionally call the read-only `SimulateCustomPolicy` API with
  `python scripts/simulate-bqi-cfn-passrole.py --aws-simulate --profile bakata`;
  that call returned **6/6 expected decisions** using SSO profile `bakata`.
  This applies no role and does not prove real CloudFormation request context.
  The remaining permissions remain an inventory, not a policy.
- A direct audit of all candidate actions against the AWS Service Authorization
  Reference snapshot (`infra/bqi/evidence/cfn-iam-service-reference-snapshot.json`)
  found that the Budgets API's CreateBudget and DeleteBudget operations both
  authorize through `budgets:ModifyBudget`, not IAM actions named
  `budgets:CreateBudget`/`budgets:DeleteBudget`. The renderer now lists only
  `ModifyBudget` and `ViewBudget`, scoped to the named budget ARN. The same
  reference says `logs:DescribeLogGroups` has no resource type, so that action
  cannot be constrained to the watchdog log-group ARN; it is explicitly
  identified as requiring `Resource: *` if retained. The archived-reference
  contract checks all 113 unique candidate action definitions and calls out
  resource-independent entries. This is not evidence that the CloudFormation
  provider's runtime calls or the rest of the policy are complete.
  Because retaining `logs:DescribeLogGroups` would require account-wide
  `Resource: *` access, the inventory now treats acceptance of that exposure
  (or evidence that the provider does not need the call) as a hard blocker;
  it is not silently folded into the exact watchdog-log-group statements.
- The same AWS reference marks ten candidate actions as permission-management
  operations: `iam:DeleteRolePolicy`, `iam:PutRolePolicy`,
  `iam:UpdateAssumeRolePolicy`, `lambda:AddPermission`,
  `lambda:RemovePermission`, `s3:DeleteBucketPolicy`,
  `s3:PutBucketOwnershipControls`, `s3:PutBucketPolicy`,
  `s3:PutBucketPublicAccessBlock`, and `sns:SetTopicAttributes`. The offline
  reference contract asserts this classification. Exact resource ARNs do not
  remove the privilege-escalation risk: role trust/inline policies, function
  resource policies, bucket protections/policies, and topic attributes require
   owner/security review and the still-unresolved permissions boundary before
   any deployable execution-role policy can be considered.
- The reference contract also cross-checks AWS resource types supported by
  each scoped action against its CloudFormation resource mapping: **158/158**
  scoped action references matched, including the Lambda-to-IAM-role
  `iam:PassRole` edge. This verifies catalog compatibility only; it does not
  prove exact ARN patterns, dependent authorization, provider read calls, or
  rollback behavior.
- The BQI trust skeleton in `infra/bqi/github-oidc-trust.json` uses the
  immutable repository identity and exact subject form
  `repo:donardi-1997@306037785/bakata@1472601840:environment:bqi-qa-<operation>`,
  with audience `sts.amazonaws.com`. It describes six roles:
  `bqi-qa-provision`, `start`, `deploy`, `backup`, `stop`, and `destroy`.
  No roles exist. The matrix is a permission-boundary design, **not a final
  deployable IAM policy**; each role's exact action/resource/condition policy
  still requires generation from the workflows and stack, Access Analyzer and
  simulator review, and owner approval. Do not fill gaps with broad policies.
- PR #149's checks completed successfully and deployment was skipped when
  inspected. Neither PR #147 nor #149 had an approving review recorded.

## MariaDB image review input

| Evidence | Result |
|---|---|
| BQI pinned image | `ghcr.io/dgcosenza/mariadb@sha256:ae27b880423b6a4499b65b37c6864cea7aa5a3dd94ced9ae938f09e5b12839f7` |
| Registry/index inspection | OCI multi-arch index; amd64 child `sha256:48982b329c46e80ed926de50441b0ffa264cb2540b9f2584feb837e2e980c16f`, arm64 child `sha256:bd1d17ec77d118ab2dbf12087bdfccd6d9a70d0a052cd92a831a5abd0933f9b9` |
| Pulled platform and version | `linux/amd64`; MariaDB `11.8.10`, Debian 13; `mariadbd --version` succeeded |
| Runtime compatibility spot-check | Image defaults to `mysql:mysql`, entrypoint `docker-entrypoint.sh`, command `mariadbd`, `/var/lib/mysql` volume; executable `healthcheck.sh` present. This is not a full application/restore compatibility test. |
| Docker Scout scan | 200 packages indexed; 0 critical/high detected on the inspected amd64 image at scan time. A zero result is scanner/database-specific and is not proof of absence of vulnerabilities. |
| SPDX | SPDX-2.3 export had 201 entries (including image metadata); 25 packages had `NOASSERTION` declared license. Local evidence file: `%TEMP%\opencode\bqi-mariadb-sbom.spdx.json`; do not treat this temporary file as a committed signed SBOM. |
| Provenance concern | Image is from third-party repository `dgcosenza/mariadb`, not the official `mariadb-docker` image repository. OCI labels point to source revision `aebb7894fa4146f1660300da3f49a0f9170b2a60`, a GitHub Actions bot commit that GitHub reports unsigned/unverified. Repository describes daily CVE-gated builds; that description is not independent attestation. |

**Security decision required:** approve this exact third-party digest with its
provenance limitations, or nominate and review a replacement immutable digest.
Do not auto-approve or change the pin silently.

### Official MariaDB 11.8 comparison (2026-12-02)

- `docker.io/library/mariadb:11.8` resolved to OCI index
  `sha256:f9c8e1499321d4fef75cd16828bfa6e64a108710ab50c27a27e27812f22afc24`.
  The amd64 manifest is
  `sha256:18a884978dccdcf201eafc7a38d0ca86fec6d37000abf68da951337e1abb4529`;
  the arm64/v8 manifest is
  `sha256:84449b541683ad2a9a5c79000aa7b83cc72b075fd8216f6aef18b8622430ef3d`.
  Both identify MariaDB `11.8.10-noble`, source
  `MariaDB/mariadb-docker` revision
  `611d3f9542fb72c990ade3d07117053a021f6f34`, and base `ubuntu:noble`.
- Same-time Docker Scout CLI `1.24.0` scan of the official index pinned to its
  digest, platform `linux/amd64`, found 211 packages from the image
  attestation and **34 high/critical findings** in
  `pkg:golang/stdlib@1.24.6`, located in `/usr/local/bin/gosu` (30 high, 4
  critical). Raw SARIF is committed at
  `infra/bqi/evidence/mariadb-official-11.8.10-amd64.sarif.json`.
- Re-scanning the current pinned third-party digest with the same CLI and
  platform indexed 200 packages and reported no vulnerable package at scan
  time; its empty SARIF snapshot is
  `infra/bqi/evidence/mariadb-pinned-current-amd64.sarif.json`. The scanner
  result is point-in-time and tool/database/VEX-policy dependent, not proof of
  absence of vulnerabilities or a Security approval.
- Thus the official image has stronger upstream provenance and matches the
  pinned MariaDB version/architecture, but the inspected official amd64
  candidate is **not a clean fallback**. Security must decide whether to
  accept the existing third-party digest, require the publisher to refresh
  `gosu`/Go stdlib and rescan a new official digest, or take another approved
  path. Nothing was changed in Compose; the digest gate remains closed.

For comparison, the previously inspected official Docker Hub MariaDB digest
`mariadb@sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5`
is `11.4.14-noble` on amd64, but Docker Scout reported 4 critical and 30 high
findings in `stdlib 1.24.6`; it is **not** a cleared fallback.

## AWS, regions, isolation, alerts, and cost

- SSO profile `bakata` resolved to account `765761474007` and
  `AWSReservedSSO_CodexAdmin`; Identity Center is in `us-east-2`. The OIDC
  provider audience is `sts.amazonaws.com`. Run BQI preflight/CloudFormation
  explicitly in `us-east-1`; never inherit the CLI's `us-east-2` default.
- Read-only discovery found no BQI stack, BQI EC2/VPC, or `bqi-qa-*` roles.
  Existing Lightsail `bakata-dev-2gb` is out of scope. No AWS mutations were
  made. BQI role policies must have no Lightsail permissions and no Diaglob or
  production resource access; BSS account-wide boundaries remain separately
  subject to owner review.
- `BudgetAlertEmail` is a required runtime parameter, not committed. The stack
  sets the owner-approved USD 50 monthly budget with USD 40/50 notifications.
  These are alerts, **not** a hard cap. SNS/watchdog email recipients remain
  unset; do not invent or reuse an unconfirmed address.
- A read-only AWS Price List API lookup in `us-east-1` returned Linux
  `t3a.small` On-Demand at **USD 0.0188/hour** (effective 2026-11-01), and
  single-AZ gp3 at **USD 0.08/GB-month**. AWS's Amazon VPC pricing page lists
  public IPv4 at **USD 0.005/address-hour**. These are list-rate inputs, not
  an account quote; no Free Tier, credits, taxes, data transfer, discounts, or
  organization pricing are assumed.
- Reproducible fixed-component floor (30-day month, 720 hours): gp3 root
  volume `30 GB × $0.08 = $2.40/month` even while the EC2 instance is stopped;
  continuously running compute is `720 × $0.0188 = $13.536`; public IPv4
  while running is `720 × $0.005 = $3.60`. Thus the known baseline is
  **$19.54/month** if running all month, before S3, backup/version growth,
  snapshots, data transfer, watchdog/Lambda/logging, and other usage. For a
  bounded example of 4 running hours/day (120 hours/month), compute is $2.256,
  IPv4 is $0.60, plus retained EBS $2.40: **$5.26/month known baseline**,
  with the same exclusions. When stopped, the current dynamic public IPv4 is
  released, but retained EBS and any retained backup/snapshot data continue
  to cost. These are lower-bound scenarios, not an estimate of the complete
  workload or a spend cap.
- Actual S3 growth, snapshot bytes, data transfer, watchdog and logging usage
  remain unmeasured; AWS Budgets notifications are not enforcement. Preparation
  cost: USD 0 additional; no billable resources were created.
- Reproduction: with the existing SSO profile, query AWS Price List
  `get-products --profile bakata --region us-east-1 --service-code AmazonEC2`
  for Linux/shared/On-Demand `t3a.small` in `US East (N. Virginia)`, and for
  `volumeApiName=gp3`, `ebsAzConfiguration=single-az` in the same location.
  IPv4 source: [Amazon VPC pricing](https://aws.amazon.com/vpc/pricing/);
  gp3 source: [Amazon EBS pricing](https://aws.amazon.com/ebs/pricing/).
  Refresh these inputs before activation; prices and account discounts can
  change.

## Changes in this review packet

- The watchdog now owns a 14-day CloudWatch log group and its role no longer
  needs `logs:CreateLogGroup`.
- After a safe-stop command succeeds or fails in the current TTL session, if EC2
  still reports the host running, the watchdog alerts and refuses to issue
  another backup/safe-stop command. A later session has a new start timestamp,
  so old commands do not block it. This avoids repeated backups on each
  five-minute watchdog cycle. This is contract-tested, not live-tested.
- Required reviewer names, alert recipient, final role policies, image
  approval, AMI ID, and owner authorization remain explicit human gates.
- `scripts/render-bqi-github-environment-proposal.py` generates
  `infra/bqi/github-environment-proposal.json` without calling GitHub. It
  describes six environments, custom `main`-only branch rules, the variables
  consumed by each workflow, and no secrets. Reviewer identities and role ARN
  values are null/unresolved; provision's CloudFormation execution-role ARN
  remains explicitly blocked. Its offline contract cross-checks the six
  environment names and variable references against the actual workflow YAML.
  This artifact does not create environments or enforce reviewer protection.

## Approval and recovery sequence

1. Obtain owner/security decision on image digest and provenance; identify
   authorized GitHub environment reviewers and an approved alert recipient.
2. Generate and review exact IAM policies for all six OIDC roles plus the
   separate CloudFormation execution role. Validate every action/resource,
   exact immutable trust subject, `iam:PassRole` target/service, permission
   boundary, Access Analyzer findings, and positive/negative simulation. Do
   not apply them as part of this preparation.
3. Configure environments `bqi-qa-{provision,start,deploy,backup,stop,destroy}`
   with named human reviewers and `main`-only deployment branch restrictions;
   add only the approved account/role variables. No reviewer identities or
   role ARNs are currently known/configured.
4. After PR approval/merge and separate explicit authorization, follow the
   activation order in `docs/bqi-qa-infrastructure.md`. Run its manual
   workflows only after the gates above. The first billable action is
   provisioning; no setup command should be run before approvals.
5. Rollback: stop through the BQI safe-stop workflow (verified backup, lock,
   containers stopped, then instance powered off); investigate watchdog/SSM
   failures manually rather than retrying destructive operations. Restore only
   a verified QA backup through the QA recovery procedure. Destroy only after
   safe-stop and explicit retention review; the backup bucket is intentionally
   retained and can continue to incur charges. Do not roll back production,
   Lightsail, or Diaglob.

## Validation evidence

- `python scripts/test-bqi-contracts.py` passed offline, including negative
  mutation contracts. The workflow contract now additionally checks explicit
  `us-east-1`, approved Ubuntu owner/architecture, exact MariaDB digest gate,
  full-main-SHA and both-CI requirements, 1-4 hour TTL, backup-first safe-stop,
  and stopped-state guard before destroy. These are static offline checks, not
  an end-to-end execution or AWS permission test.
- `python scripts/test-bqi-security-preflight.py` passed account/SSO/region
  positive and negative fixtures without AWS calls. The wrapper was also run
  against the BSS PR helper using SSO read-only APIs: account, SSO session,
  SSO credential source, `us-east-1` BQI coverage, and `us-east-2` Identity
  Center inventory all passed. The wrapper output reports `read_only: true`.
- `python scripts/test-bqi-iam-proposal.py` passed six-role trust, action
  boundary, denial, and deterministic-render contracts. The AWS IAM
  `SimulateCustomPolicy` API returned the expected decisions for **33/33**
  positive/negative scenarios on the candidate inline policies. This is a
  custom-policy simulation only: it does not test trust, an attached boundary,
  SCPs, resource policies, Access Analyzer, CloudFormation execution-role
  permissions, or a live workflow.
- IAM Access Analyzer `validate-policy` checked all 12 generated inline/trust
  documents: zero `ERROR` or `SECURITY_WARNING` findings. It emitted six
  repeated `WARNING SPECIFIC_GITHUB_REPO_AND_BRANCH_RECOMMENDED` findings for
  the six exact environment-subject trust policies, plus six
  `SUGGESTION CONFIRM_AUDIENCE_CLAIM_TYPE` findings. The trust `sub` values
  contain no wildcard and use the immutable repository ID; the analyzer warning
  is generic to GitHub environment subjects without branch claims. The
  intended branch restriction is configured on the corresponding protected
  GitHub Environment (`main`), which has not been configured or verified.
  These findings remain visible for the human IAM/security reviewer; they are
  not treated as proof the environment control exists.
- The MariaDB comparison used Docker Scout CLI `1.24.0`, `linux/amd64`, and
  digest-qualified registry references. The official 11.8.10 scan reported 34
  findings in `/usr/local/bin/gosu`; the current third-party pin reported no
  vulnerable package at that scan time. Archived SARIF is contract-checked in
  CI for counts/package identity. Neither the scan nor its archived output
  constitutes a Security decision, full compatibility test, or signed SBOM.
- The candidate provision policy was reconciled to AWS CLI
  `aws-cli/2.36.25`'s published `cloudformation deploy` implementation:
  DescribeStacks/GetTemplateSummary, CreateChangeSet, DescribeChangeSet,
  ExecuteChangeSet and the change-set-create/stack waiters, plus the dependent
  `cloudformation:TagResource` call for the two stack tags. It restricts the
  stack ARN, generated change-set prefix, region, tag keys/values and passed
  execution role; it does not allow `UntagResource`. AWS CLI may change;
  pin/re-audit its behavior before activation.
- `python -m json.tool infra/bqi/qa-stack.json` and `python -m compileall -q
  scripts` passed.
- AWS `cloudformation validate-template` in `us-east-1` accepted the template;
  this validates template syntax only, not IAM permissions or deployment.
- No infrastructure deployment, live watchdog/backup/restore, application
  compatibility test, DNS write, or protected-environment test was performed.
  No IAM roles or policy documents were created in the account.

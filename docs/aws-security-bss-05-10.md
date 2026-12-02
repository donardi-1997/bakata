# AWS security, SSO and isolation audit (BSS-05–BSS-10)

**Status:** discovery completed for the AWS read-only checks listed below; hardening
is **not applied**. This is an account with both Bakatá and Diaglob resources.
Do not apply tagging, permission-set, IAM, session-revocation, or resource changes
without the resource owner's explicit approval.

## Scope and evidence

Read-only AWS CLI checks were run on 2026-12-02 with `AWS_PROFILE=bakata`
in account `765761474007`.
`aws configure list` reported credential source `sso`; STS identified
an `AWSReservedSSO_CodexAdmin` assumed-role session.
The active environment region was `us-east-2`; infrastructure checks explicitly
targeted `us-east-1`. IAM Identity Center is in `us-east-2`.

Evidence is deliberately limited to resource metadata. No secret values, access
key IDs, customer data, or credential material are recorded here. The AWS CLI
simulator and list/describe APIs are not proof of runtime application behavior.

## BSS-05 — inventory and audit

### Inventory snapshot

| Scope | Observed resources | Classification / caveat |
|---|---|---|
| `us-east-1` | Lightsail `bakata-dev-2gb` running in `us-east-1a`; SSM managed instance online as `mi-03c850e1e5e8f0cc5`; private backup bucket `bakata-dev-backups-765761474007-us-east-1`; one dormant research ECS cluster, one coordinator Lambda, three ECR repositories, research evidence bucket | Bakatá by names, repository documentation and tags. Research environment is separate from the Lightsail host; dormant status and cost should be rechecked before any action. |
| `us-east-2` | Lightsail `diaglob-prod` stopped; five Bedrock knowledge bases; Cognito pool `diaglob-users`; three Diaglob Secrets Manager entries; Diaglob knowledge S3 bucket; one `/aws/lambda/ai-recruiter-chat` log group; AWS Backup EFS vault | Diaglob-owned production data/services. **Out of scope for modification.** An S3 bucket named `juana-chirimoya` and CodePipeline/CloudFormation buckets require owner confirmation. |
| Account/global | One active Identity Center instance; one permission set (`CodexAdmin`); GitHub OIDC provider; IAM users and roles; SAML provider; seven listed S3 buckets; organization account is the management account | S3 bucket ownership and several IAM users/resources not named Bakata or Diaglob are **unclassified**. No resource was changed. |

The regional inventory checked Lightsail, EC2 instances/VPCs/security groups,
Lambda, ECS clusters, ECR, SSM managed nodes, Secrets Manager metadata, CloudWatch
log groups, Backup vaults and CloudTrail trail/event-data-store configuration in
the two requested regions; S3 buckets were listed account-wide. It is not a
complete AWS Organizations or all-regions asset inventory. Global services,
other regions, non-enumerated services, and untagged/unindexed resources remain
to be inventoried. The `us-east-1` VPC named `proyecto-vpc` and the `us-east-2`
VPC named `MyFirstDemoVPC` are not confidently attributable from names alone.

### IAM, identity, and escalation findings

- The only existing permission set is `CodexAdmin`: session duration **8 hours**
  and AWS-managed `AdministratorAccess`. It is assigned to an Identity Center
  user in this account. This is broad administrative access, not a least-privilege
  developer profile. Preserve it as contingency until replacement access has
  been tested; do not treat it as an approved daily profile.
- IAM policy simulation for the CodexAdmin role returned `allowed` for
  `iam:CreateAccessKey`, `iam:AttachRolePolicy`, `iam:PassRole`,
  `sts:AssumeRole`, `s3:DeleteObject`, `secretsmanager:GetSecretValue`,
  `lightsail:DeleteInstance`, and `ec2:RunInstances`. This is direct evidence
  of the permission set's escalation, destructive, secret-read and spend risks.
- The account has four IAM users. One human-named IAM user has an active access
  key created 2026-08-12 and a console login profile; IAM reports the key was last
  used for STS in `us-east-2` on 2026-12-02. The key identifier is intentionally
  omitted. The user's inline `AWSRevokeOlderSessions` policy denies sessions
  whose `aws:TokenIssueTime` predates 2026-08-11; it does **not** disable an
  active long-term access key. Key ownership and legitimate use are unverified.
   Do not revoke it as part of this audit; promptly confirm ownership and rotate
   or deactivate through an approved response.
- Each of the other three IAM users also has an active access key.
  `ai-recruiter-deployer` and `ai-recruiter-lightsail` keys report no last-use
  data; the Diaglob knowledge-service user was last used by Cognito in
  `us-east-2` on 2026-11-18. Their owners must verify dependencies; no key was
  modified.
- The account summary reports no root access keys, root password present and
  account MFA enabled. This summary does not verify root MFA device health or
  all human users' MFA.
- `BakataGitHubDeployDevRole` trusts the GitHub OIDC provider for one exact
  repository/ref (`main`) and has an inline SSM deployment policy scoped to
  the Bakata deploy document and managed instance. Preserve this path; a prior
  repository note records `AssumeRoleWithWebIdentity` failure in CI, so
  end-to-end OIDC is **not** verified by this audit.
- `BakataResearchImagePublisher` is OIDC-trusted and its inline policy grants
  ECR upload actions to three Bakatá research repositories; its trust conditions
  and repository IDs must be revalidated before use.
- Access Analyzer trust-policy validation for `BakataGitHubDeployRole` returned
  one `SUGGESTION` (`CONFIRM_AUDIENCE_CLAIM_TYPE`), with no error findings. An
  `aud` condition exists; workflow federation still needs an approved end-to-end
  test.
- `BakataDevSSMRole` has `AmazonSSMManagedInstanceCore` and an inline
  backup-write policy. Do not remove or broaden it; verify its resource scope
  and SSM session boundaries separately.
- Access Analyzer `validate-policy` returned no findings for the live inline
  `BakataGitHubDeployDevRole/BakataDeployDevOnly` policy. Validating the
  repository example instead returned `INVALID_ARN_ACCOUNT` for its intentional
  `AWS_ACCOUNT_ID`/`MANAGED_INSTANCE_ID` placeholders.
- IAM Identity Center has no other existing permission sets discovered. Access
  Analyzer analyzers and AWS Config recorders were not found in either region.
  No CloudTrail trail or event data store was found in either region. This does
  not remove the default CloudTrail Event History, but it means durable,
  centrally configured trail coverage was not evidenced.

## BSS-06 — tags and isolation

Target tag schema:

| Key | Example values |
|---|---|
| `Project` | `Bakata`, `Diaglob`, `Shared`, `Unclassified` |
| `Environment` | `production`, `development`, `qa`, `research`, `shared` |
| `ManagedBy` | `CloudFormation`, `Terraform`, `Operator`, `GitHubActions` |
| `Component` | `wordpress`, `backup`, `research`, `knowledge-base`, etc. |

The Lightsail instances are tagged with `Project` and `Environment`, but not
`ManagedBy` or `Component`. The two reported EC2 VPCs and default security
groups have no complete ownership metadata. Read-only ECR tag queries found
CloudFormation system tags on the three Bakatá research repositories; the
research evidence bucket also has only CloudFormation system tags. The Bakatá
backup bucket has `Project`, `Environment` and `Purpose`, but lacks
`ManagedBy`/`Component`; the Diaglob knowledge bucket has `Project` and
`Environment`. Checks for four other S3 buckets returned either no tag set or
an access error, so their ownership/tag status remains unclassified. No
complete untagged-resource count or safe bulk-tag plan is available. `Shared`
and `Unclassified` are inventory labels, not permission boundaries.

No ABAC policy is ready to apply. Tag support and authorization-condition keys
vary by service/action; explicit ARN/resource and region scoping is required
where supported, and unsupported actions must remain unavailable or be split
into separate roles/accounts. Never use tags alone to authorize secret reads,
IAM changes, `PassRole`, network/security changes, or backup deletion.

The existing account mixes Bakatá and Diaglob production. Existing Diaglob
Secrets Manager resources and Bedrock knowledge bases are specifically
identified in `us-east-2`; no permission-set policy may grant their values or
data-plane access to Bakatá. Same-account administrators can bypass ordinary
identity-policy boundaries, so account separation is the stronger future
control. No migration or account change is included here.

## BSS-07 — permission-set and profile proposal

The proposed session durations and guardrails are recorded in
`infra/iam/bss-permission-sets.proposed.json`. It is a **design manifest, not
deployable IAM policy**: action lists and resource ARNs require a complete
ownership inventory, service authorization checks and owner review. In
particular QA has no verified isolated environment yet. No permission set or
assignment was created.

`infra/iam/aws-config-profiles.example` shows how future profile aliases can
reuse the existing `sso_session = bakata`. A profile will not work until its
permission set exists, is provisioned and is assigned. Keep `bakata` /
`CodexAdmin` as an unmodified contingency until replacement profiles have
passed positive and negative live-session tests.

## BSS-08 — protection and future separation

Keep the existing GitHub OIDC deployment trust, SSM deployment path, Lightsail
role and backup path intact. Restrict new access by exact role/resource and
region, deny IAM privilege escalation and unauthorized `iam:PassRole`, keep
secret value reads out of general developer/QA access, and deny backup deletion
outside an explicitly approved recovery role. Validate each service's
resource-level authorization support. A custom permission set alone cannot
protect Diaglob from CodexAdmin or another account administrator.

Recommended future state: separate AWS accounts for Bakatá and Diaglob, with
organization-level guardrails, delegated administration, independent audit
logging and explicitly shared services. No account migration, SCP, network
change, backup change or production modification was performed.

## BSS-09 — sessions, credentials, and audit response

There are distinct credential classes:

1. Identity Center login/session: revoke the SSO user/session centrally after
   confirming incident scope; this prevents future/federated sessions but is
   not a substitute for revoking already-issued role credentials.
2. STS role credentials already issued: they remain usable until expiry unless
   the target role has an effective explicit deny (for example, a carefully
   reviewed `aws:TokenIssueTime` revocation policy). Propagation and service
   behavior must be tested. Do not assume an Identity Center sign-out revokes
   every issued STS session.
3. IAM user access keys: disable/delete or rotate the specific key after
   owner verification. An `aws:TokenIssueTime` policy does not deactivate a
   permanent access key. The active human-user key above is a priority
   manual incident-review item.

For suspected exposure: preserve available audit evidence; identify key owner,
last use, issuing principal, affected services and dependent jobs; contain only
with an authorized change window; revoke SSO sessions and IAM keys separately;
review role trust/policies and service credentials; validate legitimate
automation; then issue replacement through approved federation and monitor.
Never put credentials or secret values in Git, tickets, shell history or logs.

No CloudTrail trail/event-data-store or AWS Config recorder was found. The
CloudTrail Event History API returned three `CreateAccessKey` events in
`us-east-1` on 2026-09-04 attributed to an Identity Center admin session; the
corresponding `us-east-2` query returned none. Event History is not equivalent to a durable
multi-region trail. These events and the active IAM keys require owner review;
they do not prove exposure or establish which key was created. Do not enable a
trail or paid delivery destination without cost approval.

## BSS-10 — validation and closeout

- `aws iam simulate-principal-policy` was run for the live CodexAdmin role and
  returned the broad `allowed` results listed above. It was not run for
  hypothetical replacement roles.
- No Access Analyzer analyzer exists in the queried regions. Access Analyzer
  `validate-policy` returned an empty findings list for the live
  `BakataGitHubDeployDevRole/BakataDeployDevOnly` policy. The repository example
  produced two `INVALID_ARN_ACCOUNT` errors because it contains placeholders.
  No policy for a proposed permission set was validated because none is ready.
- IAM simulation for `BakataGitHubDeployDevRole`, with
  `aws:RequestedRegion=us-east-1`, allowed `ssm:GetCommandInvocation` and
  `ssm:SendCommand` when the exact deploy document and managed-instance ARNs
  were supplied. It implicitly denied `iam:CreateAccessKey`, `iam:PassRole`,
  `s3:DeleteObject` and `lightsail:DeleteInstance`. This does not exercise
  GitHub OIDC trust or execute an SSM command.
- No live negative/positive tests were run for BakataDeveloper, BakataQA,
  BakataReadOnly or BakataFinOps; those permission sets do not exist.
- No Diaglob or production isolation test was attempted. Absence of sampled
  `us-east-1` resources is not proof of isolation across all regions/services.
- Cost incurred by this work: **USD 0** in resource creation; only read-only
  control-plane queries, IAM simulation and policy validation were performed.
  No deployments or data-plane writes were executed.

### Approval gates / next actions

1. Security owner confirms ownership and response plan for the active IAM user
   key, and whether the console user is still needed.
2. Resource owners classify `juana-chirimoya`, portfolio/CodePipeline buckets,
   demo VPCs/log groups and any additional services/regions.
3. Complete account-wide and global resource discovery; inventory S3/ECR tags,
   IAM user key last-use metadata, role trust/policies, GitHub OIDC subject and
   CloudTrail event history. Avoid reading secret values.
4. Design and validate service-specific least-privilege policy documents and
   CloudFormation/other IaC for all five proposed permission sets. Use IAM
   Access Analyzer policy validation and offline mutation tests before review.
5. Obtain written approval before provisioning permission sets/assignments,
   tagging any AWS resource, changing roles, or revoking sessions/keys.
6. Verify GitHub OIDC with a non-production approved workflow; preserve rollback
   access through CodexAdmin until all replacements pass.
7. Re-run positive and negative live-session tests, test explicit Diaglob and
   production denials, then separately approve a reviewed PR and any AWS
   application.

The reusable read-only checker is `scripts/aws-security-preflight.py`. It
confirms credential provenance, STS account/SSO role, configured region, SSO
instance, account-wide S3 bucket names and Lightsail metadata in both target
regions. It does not enumerate every service and is not a replacement for this
full audit. Offline tests are in `scripts/test-aws-security-preflight.py`.

### BSS progress

| Workstream | Status |
|---|---|
| BSS-01–04 | Reported complete by requester; current SSO profile and STS identity reverified. |
| BSS-05 | **Partial** — read-only two-region inventory and IAM review; remaining global/region/resource ownership gaps listed above. |
| BSS-06 | **Design only** — tag schema defined; complete tag inventory and safe changes pending. |
| BSS-07 | **Not ready** — session durations/profile pattern prepared; deployable least-privilege policies and assignments pending inventory and review. |
| BSS-08 | **Partial** — existing boundaries documented; same-account administrator bypass remains; account separation is future work. |
| BSS-09 | **Partial** — revocation distinctions and response runbook documented; no revocation performed and durable CloudTrail not evidenced. |
| BSS-10 | **Partial** — admin simulation completed; Access Analyzer, alternate profile sessions and isolation tests not run. |

This report does not claim BSS-05–BSS-10 complete. The local proposal artifacts
are not yet committed or submitted as a PR.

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
| `us-east-1` | Lightsail `bakata-dev-2gb` running in `us-east-1a`; SSM managed instance online; private backup bucket; research ECS cluster, coordinator Lambda, three ECR repositories, research evidence bucket; one target group, two CloudFront distributions, WAF ACL, ACM certificate, two Route 53 zones | Bakatá resources identifiable by names/docs/tags are distinct from the legacy networking/CDN resources, whose owners are unconfirmed. No EC2 instance, App Runner service, MemoryDB cluster or ElastiCache cache cluster was returned by the direct list calls. |
| `us-east-2` | Lightsail `diaglob-prod` stopped; five Bedrock knowledge bases; Cognito pool; three Diaglob Secrets Manager entries; Diaglob knowledge S3 bucket; API Gateway `ApiMoney` with `dev`, `test`, and `prod` stages; one `portfolio-git-to-s3` CodePipeline; one Step Functions state machine; 55 active and 8 inactive ECS task definitions; AWS Backup EFS vault | Diaglob-owned production data/services and some portfolio resources; the API, Step Functions and all task definitions require owner confirmation. `ecs list-clusters` returned no cluster, and the task definitions are not proof of running tasks. **Out of scope for modification.** |
| Account/global | One active Identity Center instance; one permission set (`CodexAdmin`); GitHub OIDC provider; IAM users and roles; SAML provider; seven listed S3 buckets; organization account is the management account | S3 bucket ownership and several IAM users/resources not named Bakata or Diaglob are **unclassified**. No resource was changed. |

`ec2 describe-regions --all-regions` returned **17 enabled regions**. A
read-only service-count sweep covered EC2 instances/VPCs/security groups,
Lambda, ECS clusters, ECR, SSM managed nodes, Secrets Manager, CloudWatch Logs,
Backup vaults, Lightsail, RDS, API Gateway, Bedrock knowledge bases and
CloudTrail across those regions. It returned zero EC2/RDS instances and zero
CloudTrail trails in all 17. The only ECS cluster is in `us-east-1` and is
`ACTIVE` but has zero services, running/pending tasks and registered container
instances. Three ECR repositories, one Lambda, and the SSM managed instance
are in `us-east-1`; three secrets, one Backup vault, one API Gateway REST API
and five Bedrock knowledge bases are in `us-east-2`. Two CloudWatch log groups
also appear in `sa-east-1`; their owner is unclassified. Lightsail checks
returned the two known instances in the infrastructure regions; the API is
unsupported in `ap-northeast-3` and `us-west-1`, so those two checks are not
proof of absence. No matching resources were returned in the other regions for
the queried services.

Resource Explorer has two local indexes (in `us-east-1` and `us-east-2`), with
no cross-region aggregator. Their `*` searches returned 135 and 187 indexed
records respectively (including global IAM/service records). The East 1 index
also contains legacy ElastiCache user/user-group and MemoryDB ACL/parameter
records; direct list calls found no cache or MemoryDB clusters. The East 2
index contains 32 API Gateway component records, 4 CodePipeline/webhook
records, and 55 active plus 8 inactive ECS task definitions. Direct ECS queries
found no East 2 cluster, so task definitions are not evidence of running
workloads. Index searches did not cover the other 15 enabled regions, and the
service-count sweep is not a complete inventory of every AWS service. Global
and regional inventory is materially improved but still incomplete. Detailed
resource-name, tag and policy review focused on `us-east-1` and `us-east-2`;
other services/resources in every region, organization-level sharing, and
unindexed resources still need owner classification. The `us-east-1` VPC named
`proyecto-vpc` and the `us-east-2` VPC named `MyFirstDemoVPC` are not confidently
attributable from names alone.

### Account-wide regional tag API sweep (2026-12-02)

`aws resourcegroupstaggingapi get-resources` completed successfully in all 17
enabled regions using the existing SSO profile. It returned 83 tagged-resource
mappings: 34 in `us-east-1`, 47 in `us-east-2`, and 2 in `sa-east-1`; the
other 14 regions returned zero mappings. This is a **tagged-resource-only**
view: it cannot count untagged resources, and service/API coverage varies. The
two `sa-east-1` resources remain unclassified; the sweep did not persist their
ARNs or tag values. These counts must not be read as an account-wide asset or
untagged-resource count.

### Additional ownership and tag checks (2026-12-02)

Read-only metadata calls extended the classification review; these are leads,
not proof of ownership:

| Finding | Classification / action |
|---|---|
| CloudFormation stacks `bakata-research-image-publisher` and `bakata-research-foundation` in `us-east-1` have no user tags | Names suggest Bakatá research, but confirm stack owners and template-managed tag propagation before proposing tag updates. No stack/resource tags were changed. |
| `ApiMoney` in `us-east-2` returned an empty API Gateway tag set; `portfolio-git-to-s3` returned no CodePipeline tags | Owner and environment remain unconfirmed; no API/pipeline policy scope should be inferred from names. |
| `demoStateMachine` exists in `us-east-2` and returned no tags | Unclassified; no execution or definition was read. |
| SSM parameter `/diaglob/prod/shopify/partner-api-token` is `SecureString` and returned no tag metadata | Diaglob production; parameter value was not read. Keep all Bakatá access to its value denied. |
| CloudFront distribution `adrianguerra.net` points to `portfolio-felipe-guerra` S3 website origin; another distribution is named for AI Recruiter. Route 53 zones include `diaglob.tech` and `adrianguerra.net` | Likely separate application/domain ownership, but confirm with owners; treat as shared/unknown and exclude from Bakatá policies until confirmed. No record values were collected. |
| `us-east-2` has `MyFirstDemoVPC` subnets named `MyFirstSubRedA/B`; other default VPC subnets have no tags | Demo VPC ownership is unknown. A security group description allows public HTTP/HTTPS for an ECS Express Gateway ALB; direct ENI and ELBv2 queries returned no matching interfaces/load balancers for the inspected groups, so current attachment/runtime was not established. Do not alter network rules without owner and dependency review. |

These targeted calls do not close the all-service inventory: tag APIs differ
by service, and an empty or inaccessible tag response is not proof that a
resource is unowned. They do not establish that absent networking attachments
or current traffic are impossible.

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
- Two AI-Recruiter IAM users are unclassified relative to this Bakatá/Diaglob
  boundary. Their policies allow access to application S3/DynamoDB data; one
  additionally permits `bedrock:InvokeModel` and `bedrock:StartIngestionJob`
  on `Resource: "*"` in `us-east-2`. IAM simulation confirmed exact-resource
  `s3:GetObject` and `dynamodb:Scan` for one user, plus the two Bedrock actions
  for the other; it denied tested IAM key creation, `PassRole`, and secret
  reads. No application data or model was accessed. Confirm ownership and the
  unscoped Bedrock actions before treating these keys as acceptable.
- The Diaglob knowledge-service user's policies are scoped to Diaglob KB/S3
  resources and include deletion on owned production knowledge data and a
  `PassRole` to its Bedrock service role. The `PassRole` condition limits the
  recipient service. A wildcard-resource simulation lacked required resource
  tags and S3 prefix context, so its implicit-deny results are **not** evidence
  that valid tagged requests are denied.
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
- Access Analyzer trust-policy validation for `BakataGitHubDeployDevRole` returned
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
- Access Analyzer `validate-policy` returned no findings for the live
  Bakatá backup-writer, research ECR-publisher/coordinator, AI-Recruiter
  deploy/runtime, and Diaglob knowledge inline/managed identity policies. This
  checks document quality, not whether every permission is necessary or whether
  runtime resource conditions are effective.
- IAM Identity Center has no other existing permission sets discovered. Access
  Analyzer analyzers and AWS Config recorders were not found in the two regions
  inspected. No CloudTrail trail was found across the enabled regions; event
  data stores were not found in `us-east-1` or `us-east-2`. This does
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
`ManagedBy` or `Component`; their `Project` values also differ in case
(`bakata` versus `DIAGLOB`) from the canonical value examples above. The two
reported EC2 VPCs and default security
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
`infra/iam/bss-permission-sets.proposed.json`. The
`infra/iam/bss-permission-sets-deny-all.template.json` scaffold defines the five
permission sets with the requested session durations, a required Identity
Center ARN parameter, explicit deny-all inline policies, and no assignments or
managed-policy attachments. It grants no access and is **not** a usable
least-privilege policy. CloudFormation `validate-template` accepted it and
Access Analyzer policy validation returned no findings for its deny-all
statement. Do not provision or assign it as a substitute for final policies.
No permission set or assignment was created.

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

No CloudTrail trail/event-data-store or AWS Config recorder was found in the
scoped checks. The
CloudTrail Event History API returned three `CreateAccessKey` events in
`us-east-1` on 2026-09-04 attributed to an Identity Center admin session; the
corresponding `us-east-2` query returned none. Event History is not equivalent
to a durable multi-region trail. These events and the active IAM keys require
owner review;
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
  Eight live Bakatá/Diaglob/application identity policies were also validated
  with no findings. No functional allow policy for a proposed permission set
  was validated because none is ready.
- CloudFormation `validate-template` accepted
  `bss-permission-sets-deny-all.template.json`; Access Analyzer returned no
  findings for the fail-closed deny statement. These checks validate syntax and
  the deny policy only, not functional replacement access or policy scope.
- IAM simulator confirmed `ai-recruiter-deployer` can read S3 objects and scan
  its named DynamoDB table, while `ai-recruiter-lightsail` can invoke Bedrock
  models and start ingestion jobs on wildcard resources in `us-east-2`.
  Simulation denied the tested IAM key creation, `PassRole`, secret-read and
  unrelated deletion actions. These identities are not part of the requested
  Bakatá roles and their owners must classify/approve their continued use.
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
- Offline tests passed: five BSS template/manifest tests and two AWS preflight
  tests. The live preflight passed account, SSO credential-source and SSO role
  checks. CloudFormation template validation and Access Analyzer validation
  passed for the deny-all scaffold.
- Cost incurred by this work: **USD 0** in AWS resource creation; only read-only
  control-plane queries, IAM simulation and policy validation were performed.
  No deployments or data-plane writes were executed.

### Approval gates / next actions

1. Security owner confirms ownership and response plan for the active IAM user
   key, and whether the console user is still needed.
2. Resource owners classify `juana-chirimoya`, portfolio/CodePipeline buckets,
   demo VPCs/log groups and any additional services/regions.
3. Complete inventory of services not covered by the 17-region selected-service
   sweep and classify the remaining S3/tag and legacy resource ownership. Avoid
   reading secret values.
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
confirms credential provenance, STS account/SSO role, configured region, the
enabled-region list, SSO instance, account-wide S3 bucket names and Lightsail
metadata in both target regions. It does not enumerate every service in every
enabled region and is not a replacement for this full audit. Offline tests are
in `scripts/test-aws-security-preflight.py`.

### BSS progress

| Workstream | Status |
|---|---|
| BSS-01–04 | Reported complete by requester; current SSO profile and STS identity reverified. |
| BSS-05 | **Partial** — 17-region selected-service sweep, Resource Explorer searches in two regions, and IAM review; complete service inventory and ownership classification remain. |
| BSS-06 | **Partial** — schema and selected current-tag evidence; complete resource-tag audit and approved correction plan remain. |
| BSS-07 | **Not ready** — session durations/profile pattern and deny-all IaC scaffold tested; functional least-privilege policies and assignments remain blocked on ownership/scope. |
| BSS-08 | **Partial** — existing boundaries documented; same-account administrator bypass remains; account separation is future work. |
| BSS-09 | **Partial** — revocation distinctions and response runbook documented; no revocation performed and durable CloudTrail not evidenced. |
| BSS-10 | **Partial** — simulations and eight existing-policy validations completed; Access Analyzer analyzers, alternate-profile sessions and isolation tests not run. |

This report does not claim BSS-05–BSS-10 complete. Changes are on
`security/bss-05-10` in draft PR #149. CI run `46996130631` passed for commit
`0ab0954` (`checks: success`; `deploy_dev: skipped` because the event was a
pull request). GitHub reported a non-blocking Node.js 20 deprecation warning
for the setup-node action. Any later PR head requires its own successful check.
No AWS changes are authorized by this PR.

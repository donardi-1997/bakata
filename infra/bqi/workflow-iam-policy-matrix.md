# BQI GitHub OIDC IAM policy matrix — review input, not deployed

All role trust subjects must be exact (immutable repository identity):

`repo:donardi-1997@306037785/bakata@1472601840:environment:bqi-qa-<operation>`

Audience is exactly `sts.amazonaws.com`. See `github-oidc-trust.json` for
trust-policy skeletons. Each GitHub environment must be protected by human
reviewers and restricted to `main`; the role subject must not use a branch
wildcard, `pull_request`, or repository-wide subject.

| Role | Minimum intended permissions | Hard resource boundary |
|---|---|---|
| `bqi-qa-provision` | `sts:GetCallerIdentity`; `ec2:DescribeImages`; `cloudformation:ValidateTemplate`, `DescribeStacks`, `GetTemplateSummary`, `CreateChangeSet`, `DescribeChangeSet`, `ExecuteChangeSet`, `TagResource` (CreateChangeSet dependency); `iam:PassRole` | Fixed `bakata-bqi-qa` stack/change sets; generated change-set prefix `awscli-cloudformation-package-deploy-*`; exact BQI-only stack tag keys; exact `bqi-qa-cloudformation-execution` role with `iam:PassedToService=cloudformation.amazonaws.com`; no direct EC2, IAM-create, S3, or SSM |
| `bqi-qa-start` | `sts:GetCallerIdentity`; `cloudformation:DescribeStacks`; `ec2:DescribeInstances`, `StartInstances`, `CreateTags` restricted to `BakataStartedAt` and `BakataExpiresAt`; `ssm:SendCommand`, `GetCommandInvocation` | Instance ID read from fixed stack outputs and carrying both BQI/QA tags; exact `BQI-QA-Bootstrap` document |
| `bqi-qa-deploy` | `sts:GetCallerIdentity`; `cloudformation:DescribeStacks`; `ssm:SendCommand` | Same fixed instance and exact `BQI-QA-Deploy` document |
| `bqi-qa-backup` | `sts:GetCallerIdentity`; `cloudformation:DescribeStacks`; `ssm:SendCommand`, `GetCommandInvocation` | Same fixed instance and exact `BQI-QA-Backup` document |
| `bqi-qa-stop` | `sts:GetCallerIdentity`; `cloudformation:DescribeStacks`; `ec2:DescribeInstances` (state check and waiter); `ssm:SendCommand`, `GetCommandInvocation` | Same fixed instance and exact `BQI-QA-SafeStop` document; no direct stop/start permission |
| `bqi-qa-destroy` | `sts:GetCallerIdentity`; `cloudformation:DescribeStacks`, `DeleteStack`; `ec2:DescribeInstances` | Exact `bakata-bqi-qa` stack ARN only; the workflow checks for a stopped instance and retains the backup bucket. IAM cannot enforce the stopped-state precondition by itself. |

`GetCommandInvocation`, `DescribeStacks`, `DescribeInstances`,
`ValidateTemplate`, `DescribeImages`, `GetCallerIdentity`, and some
CloudFormation create/describe APIs require `"Resource":"*"` because AWS does
not support resource-level scoping for those APIs. Keep these in separate
read-only statements; never combine them with mutating actions. Use request-tag
conditions where the target API supports them.

`scripts/render-bqi-iam-proposal.py` deterministically renders
`infra/bqi/oidc-role-proposal.json` from this role boundary and the workflow
names. It is a proposal only. `scripts/test-bqi-iam-proposal.py` checks exact
trust subjects, role/action boundaries, and deterministic rendering.
`scripts/simulate-bqi-iam-proposal.py --profile bakata` evaluates 29
positive/negative custom-policy scenarios with the AWS IAM Policy Simulator;
it does not evaluate OIDC trust, deployed boundaries, SCPs, resource policies,
or actual workflow behavior. Simulation does not replace Access Analyzer or
review of service-specific resource/condition semantics.

The CloudFormation execution role is separate from the GitHub provision role.
It must be scoped to the resources in `qa-stack.json`, QA names/tags and
`/bqi/qa/` IAM path, and pass only the exact QA instance role to EC2. It must not
have Lightsail, production, `iam:*`, broad `ssm:SendCommand`, or unrestricted
resource creation. Review every CloudFormation resource type and the exact IAM
actions with IAM Access Analyzer and policy simulation before configuring the
role ARN. CloudFormation's resource creation APIs have different resource/tag
support; do not guess a blanket policy or attach AdministratorAccess to make a
deployment pass.

### Current IAM status

The stack defines only the QA EC2 instance role and tightly scoped Lambda
watchdog role. GitHub role ARNs and `BQI_AWS_ACCOUNT_ID` are not configured;
no OIDC roles, policies, permission boundary, or GitHub environment reviewers
were created. Provisioning remains blocked until an owner/admin builds,
simulates, reviews, and configures the exact roles above.

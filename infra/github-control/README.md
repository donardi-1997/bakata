# BGC-03a — dedicated empty key storage

Prerequisite: BGC-01 merged (#308). Owner screenshot confirms installation
selected only Bakatá with Administration write and Metadata read. Independently
verify App identity, installation permissions, and repository selection via
read-only authentication during BGC-04. Owner screenshots identify the private
App ID `6122381` and installation ID `190603086`. Bind both identifiers to
the expected repository and owner IDs from BGC-01; they are identifiers, not
credentials or proof of successful authentication. Reject mismatched identities.

This template creates exactly one initially empty Secrets Manager secret in
account 765761474007 / us-east-1. No IAM role, resource policy, Lambda, new KMS
key, secret version or credential is provisioned. Uses AWS managed Secrets
Manager encryption by default. Retain on deletion/replacement. Existing
administrator grants are unchanged; this is not yet proof of credential
isolation. Do not load key until the exact access boundary and trusted owner
loading procedure are approved. Never retrieve the PEM through chat or store
it in a public repository, CFN parameter, Actions artifact or log.

Review exact commit CI and a CREATE change set for stack
bakata-github-control-credentials, requiring exactly one Add of
AWS::SecretsManager::Secret, no IAM capabilities, no replacement or removal.
Verify metadata via DescribeSecret (never GetSecretValue); no versions initially.
Use termination protection for the deployed stack. Estimated incremental
storage USD 0.40/month plus requests (verify regional pricing before activation).

BGC-03b must establish distinct worker/caller/approval identities and prove
caller cannot read key, edit worker, or forge owner approval. No activation of
administrative writes, no ECR release change. Key loading and rotation will
be documented after identity and access review. Preserve read-only portal.

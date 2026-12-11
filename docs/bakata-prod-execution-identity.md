# BCO — Production execution identity (offline proposal)

## AWS read-only reconciliation, 2026-12-11

- STS account matched the target registry; existing GitHub OIDC provider accepts sts.amazonaws.com.
- The registered production node is Online; the SSM document Bakata-Prod-Deploy is Active, version 1. GetDocument version 1 content matches the repository JSON semantically. DescribeDocument returned the SHA-256 recorded in the proposal.
- IAM GetRole returned NoSuchEntity for BakataReleaseProductionPreflight and BakataReleaseProductionExecution. This does not establish absence of other deploy roles.
- The installed host wrapper, runtime, backup and receipt channel were not verified. No SSM command or AWS mutation was performed.

## Identity boundaries

Keep the existing read-only portal GitHub App and preflight role unchanged. The new role proposal allows only SendCommand on the exact registered PROD node and exact account-owned SSM document. No shell document, QA, IAM, secrets, PassRole, or wildcard command/output permissions. In particular GetCommandInvocation does not support resource-level scoping (AWS service authorization reference); design a separate sanitized receipt channel before granting output access.

The proposed role intentionally has no trust policy and must not be provisioned from this file. A GitHub App dispatch does not establish the owner's identity in GitHub actor_id: verify the actual dedicated dispatcher account's immutable ID, bind the portal authorization to the Cognito subject and immutable request, and record sanitized evidence of the actual OIDC claims. Do not copy the human owner ID into the bot claim or broaden trust to make an assumption succeed. The GitHub Actions workflow name claim is not equivalent to a reusable workflow path; a dedicated reusable workflow with job_workflow_ref should be reviewed before granting live trust. Verify immutable sub opt-in if applicable. Require protected main, exact workflow identity, explicit dispatch, pinned document version/hash, and a fresh preflight. An IAM document ARN by itself does not pin its version. The caller must specify version and hash, and privileged document writers must remain separately controlled.

No workflow or portal is enabled. QA remains paused. Coordinate with Agent 3 before any host changes, validate the installed wrapper and receipt, and test negative IAM cases (wrong document, wrong node, wrong ref/actor and QA). A separate approval of the reviewed provisioning change is required.

References: https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_iam-condition-keys.html ; https://docs.aws.amazon.com/service-authorization/latest/reference/list_ssm.html .

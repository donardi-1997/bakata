# BGC-03c — separate invocation identity

Live preflight: the connected IAM user inherits AdministratorAccess and
Billing through its administrators group. No permissions boundary. Do not
edit the user or group, revoke sessions, or remove access without a reviewed
owner-approved cutover. The existing owner administration path must be tested
independently; keeping it in the same agent defeats isolation.

IAM Identity Center is ACTIVE in us-east-2 in account 765761474007. Existing
permission set CodexAdmin (PT8H) is not a candidate for this invocation path.
The AWS MCP API available here exposes no identity/profile selector. AWS
documents OAuth as a single-identity session (reauthentication to switch);
multi-profile selection applies to the SigV4 local MCP proxy, not OAuth.
Actual hosted connector support for selecting the new SSO permission set is
unverified. See https://docs.aws.amazon.com/agent-toolkit/latest/userguide/multi-account-access.html
and https://docs.aws.amazon.com/signin/latest/userguide/aws-mcp-server.html.

This template creates only an unassigned permission set in the Identity
Center region, with PT1H session duration. The inline policy permits exact
bootstrap alias invocation in us-east-1 and two AWS Sign-In OAuth actions
scoped to the AWS MCP service principal. The latter matches the currently
observed AWS-managed AWSMCPSignInOAuthAccessPolicy statement but is pinned
inline to avoid silently inheriting future additions. No users, account
assignments, passwords, access keys, IAM role changes or managed policies.
No GitHub credential access. PT1H is the configured SSO session duration,
not a guarantee of OAuth refresh-token expiry.

## Acceptance and cutover (owner decision required)

1. Review CI and a CREATE change set for a new us-east-2 stack with exactly
   one Add AWS::SSO::PermissionSet. Verify account/instance and actual quotas.
2. Owner selects a separate Identity Center principal/group with no admin
   assignments and explicitly approves the account assignment. Do not
   assign to CodexAdmin or reuse existing administrative group. Verify
   provisioning, exact generated SSO role and absence of other grants.
3. Owner signs into ChatGPT AWS connector with the restricted SSO identity
   if supported. Do not pass passwords, tokens or keys into chat.
   Before key loading, disconnect/revoke the privileged agent session
   through owner-controlled settings and verify there is no other available
   privileged AWS tool/session. Preserve owner administration outside agent.
   If hosted connector cannot select the role, stop and use a separately
   reviewed connector integration; do not fall back to the broad IAM user.
4. Confirm actual connector STS identity, successful health call and
   negative permission probes using synthetic resources, never GetSecretValue
   on the real PEM. Simulate generated role and check effective trust,
   assignments, alternate sessions and escalation paths. Require denial of
   IAM changes, role passing/assumption, Lambda mutation, approval writes
   and secret reads. An implicit deny or simulated policy alone is not
   enough to establish end-to-end isolation.
5. Keep bootstrap alias unchanged. A later separately reviewed audit/plan
   alias and approval architecture require explicit permission-set revision.
   Credential loading remains blocked until BGC-04/05 prerequisites.

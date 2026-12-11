# BGC-03b — inactive audit boundary candidate

BGC-03a #309 merged at 689367d0; credential stack CREATE_COMPLETE with
termination protection and zero secret versions. No key has been loaded.

## Live preflight

The AWS connector's current IAM user was simulated in account 765761474007
against the actual secret ARN and proposed worker, approvals table and role
resources. All eight checks returned allowed with no missing context:
GetSecretValue, PutResourcePolicy, UpdateFunctionCode,
UpdateFunctionConfiguration, InvokeFunction, PutItem on approvals,
CreatePolicyVersion and PassRole. These are IAM simulations, not real
secret reads or write tests. The current identity fails the BGC-01 isolation
gate. Simply attaching an invoke-only policy or assuming a restricted role
from the same privileged identity does not remove its other privileges.
Do not load the key while this identity can read it or modify its custodian,
approval records or authorization policies.

Lambda account settings: concurrency limit 10, unreserved 10, seven existing
functions. No reserved concurrency is requested. Recheck before activation.

## Candidate scope

The inactive template provisions a dedicated Lambda execution role with only
two log-stream actions, a retained 30-day log group, a health-only function,
an immutable initial version with bootstrap alias, and an unattached policy
allowing invocation of that alias only. No IAM user, access key, caller
trust, secret read, GitHub network action, approval service, API Gateway,
public URL, schedule, event source, or runtime access to ECR. The handler
returns blocked for every operation except the exact health request; it never
echoes input. The alias is only a bootstrap probe, not a mutable production
release channel. Future code/version upgrades require separate review.
Do not attach the caller policy to the existing admin identity.

## Activation gates

1. Review exact-head CI, structural CloudFormation validation and a change set
   restricted to the six listed resources, with IAM review. This is a proposed
   inactive deployment, not authorization to grant credential access.
2. Verify if the connected AWS integration supports a separately configured
   least-privilege identity. Use a dedicated owner-managed principal with only
   the reviewed invoke policy; ensure it has no alternate route to admin.
   Do not create a new long-lived access key or change existing connector
   permissions silently. An IAM permissions boundary can constrain identity
   policies but does not establish isolation from other available credentials
   or arbitrary privileged role assumptions.
3. The owner must decide how to remove or separate the currently available
   broad admin channel before key activation. Verify actual identity and
   policy evaluation, including alternate identities, resource policies,
   role trust, indirect escalation and approval access. Deny key read, worker
   modification, approval writes, policy changes and role passing for the
   caller. Live negative tests must never read the actual PEM: use synthetic
   resources/credentials and non-mutating probes. No claim of isolation based
   on simulation alone.
4. Implement and validate the real read-only adapter, secret boundary and
   owner approval service in later increments. Only then review loading the
   key. No GitHub writes or ECR release changes in this increment.

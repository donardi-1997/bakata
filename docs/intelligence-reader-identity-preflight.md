# BIF-01C — Reader identity preflight, 2026-12-07

## Read-only AWS verification

Account and region matched the production stack. CloudFormation
`bakata-prod-dropi-reader-identity` is CREATE_COMPLETE with termination
protection enabled and EnableReader=false. IAM Roles Anywhere reader
anchor and profile remain disabled; writer anchor and profile remain enabled.
Reader profile duration is 900 seconds; its session policy matches the
single inline role policy. No managed policies are attached to the reader.
Trust is restricted to the dedicated reader anchor, account and certificate CN.

The pinned secret metadata reports the approved version as AWSCURRENT, no
scheduled deletion, and no customer KMS key configured. The secret value
was not fetched. Four SimulatePrincipalPolicy calls checked four actions each:

| Context | GetSecretValue | PutSecretValue | DeleteSecret | DescribeSecret |
|---|---|---|---|---|
| Exact ARN, version, AWSCURRENT | allowed | implicitDeny | implicitDeny | implicitDeny |
| Wrong version | implicitDeny | implicitDeny | implicitDeny | implicitDeny |
| Wrong stage | implicitDeny | implicitDeny | implicitDeny | implicitDeny |
| Other ARN | implicitDeny | implicitDeny | implicitDeny | implicitDeny |

This is identity-policy simulation, not a real session or proof of all
runtime authorization conditions.

## Production host verification

SSM commands 63223b5a-9e9b-4156-a2a3-3ae26198cc41,
88f4cda3-8dd0-4e0e-823c-d2e0805c3211 and
b911f287-1fbd-404d-827c-b24b1f7cc9f8 succeeded on the verified production
host. The reader PKI directory and authority/client subdirectories are
root:root 0700; CA and leaf keys are root:root 0400. The leaf verified for
SSL client purpose, its public key matched the private key, and it expires
2027-03-07 16:03:48 UTC. CA fingerprint matched the prior evidence.
The installed signing helper under /opt/bakata/credential-broker is
root:root 0755, version 1.8.6, observed SHA-256
3553fdc515e5682541a9ebdd37031ec7f461169aa13ccbb6fbd5b7259644113d.
This observed hash is not an independent provenance verification.
System Python can locate boto3.

No key, token, secret value or session credentials were output. No
GetSecretValue, CreateSession, firewall mutation, provider request or
activation was attempted. No QA change or store restart.

## Next acceptance gate

- Review production boot recovery deployment and availability impact;
  merged #262 proves mock dependency behavior, not real boot persistence.
  Keep the reader disabled until the independent lifecycle gates are met.
- Verify signing helper provenance and bind the dedicated reader certificate
  and fixed role/profile/anchor to a host-only credential source. Never
  fall back to the writer, instance metadata, environment credentials or
  a default AWS profile.
- Once activation is approved, use a bounded session test with sanitized
  identity evidence only; do not print the helper credential-process output.
  Verify STS identity before any separately authorized pinned secret read.
  Closing an anchor/profile prevents new sessions but does not itself
  prove revocation of previously issued credentials.
- Capture remains a separate, explicitly authorized bounded operation.
  The approved secret version must be rechecked before use; never silently
  follow a rotated version. No supplier traffic during authentication tests.

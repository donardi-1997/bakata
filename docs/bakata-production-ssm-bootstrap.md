# Production replacement — SSM bootstrap (2026-12-08)

New Lightsail candidate bakata-prod-2gb ARN ...Instance/217479b8-64a9-4899-bc8e-15972f14a381, private IP 172.26.0.229. Original production and QA remain active/unmodified. Fresh Ubuntu 24.04, not restored. Snapshot bakata-prod-migration-20261208-baseline available, application restoration unverified.

Use dedicated BakataProdSSMRole from infra/iam/bakata-prod-ssm-role.template.json. Policy mirrors restricted QA managed-node core; no backup, catalogue credential, S3, Secrets Manager, or sts:AssumeRole permission. No operator or GitHub privilege grant. SSM node registration is separate from release authorization.

AWS inventory found zero State Manager associations and zero maintenance windows at preparation. Recheck before registration. Create one short-lived activation (registration limit 1) locally, never record activation code in Git/chat/logs. Use authorized Lightsail SSH session on exact new candidate only; verify private IP, install/verify official SSM agent, register, verify unique Online node/IP/role and expire/delete activation. Do not reuse original SSM identity. No DNS, static IP, database, or old-instance changes until restore and cutover gates pass.

Provisioning is not evidence of deployment readiness. Existing production target registry remains bound to original instance until controlled cutover. Further application-specific permissions require separate review.

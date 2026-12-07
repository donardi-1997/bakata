# BCO-08b — portal provisioning preflight

Read-only verification; no provisioning commands. The portal is independent
of both Lightsail hosts. Verify exact source SHA on fetched main, checksums,
ZIP entry allowlist and contents against immutable Git blobs, and template
bytes. A valid package is not a signed release or deployment authorization.
The CLI accepts an already obtained exact-run package; confirm the portal
and Foundation workflow results for the exact main SHA separately.
AWS observations require expected account, region, Lambda capacity and an
explicit private versioned S3 bucket. Missing data or failed checks block
readiness; no bucket-policy mutation. S3 policy-status absence is unknown,
not assumed private. Verify the object version and digest separately before
a reviewed CloudFormation change set. This tool always emits NO-GO and
provisioned=false. No creation of buckets, stacks, IAM, users or DNS.

## Budget proposal (USD/month, 2026-12-06)

Administrative use assumption: 1–5 direct Cognito users, 10,000 HTTP requests,
128 MiB Lambda average 1 second, 100 MiB logs and 50 MiB stored release
packages. API Gateway HTTP API ~$0.01; Lambda request + compute ~$0.023
before shared free-tier allowances. Cognito Essentials has 10,000 direct
MAUs free per account/organization under current published terms. Logs,
S3, data transfer and account usage may add charges. Planning allowance
USD 1–3/month incremental for the initial portal, USD 5/month alert target;
not a spending cap or a binding quote. No new Lightsail, NAT gateway,
provisioned concurrency, SMS MFA, custom domain fees or background collector
included. Public endpoint abuse, existing shared free-tier usage, tax and
later telemetry may change actual cost.
Sources: https://aws.amazon.com/cognito/pricing/
https://aws.amazon.com/api-gateway/pricing/
https://aws.amazon.com/lambda/pricing/
https://aws.amazon.com/s3/pricing/
https://aws.amazon.com/cloudwatch/pricing/

Owner approval of portal-specific budget, authenticated user enrollment,
versioned private package storage, object digest and reviewed change set
remain required. First acceptance on default API Gateway HTTPS endpoint;
custom domain later after DNS ownership and ACM validation.

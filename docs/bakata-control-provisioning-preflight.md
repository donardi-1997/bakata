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

## Live provisioning record — 2026-12-07

- #229 merged 9ba43e698b3188bfdfaaf44e6dee01d1b5a56f0a; Foundation 47821472054 and portal 47821471778 passed on main. Artifact 16060542352, outer SHA256 f1d67181b498bfa5c302e20cdb22a9f388825457b66aebbdb237a466c40264d1; portal.zip SHA256 2e2443dd4c8c2e117a3280f685200938d7da4ff2eae8ae3316ffe311a8fabfeb, 8406 bytes. Git blob contents were checked. #230 merged fa008f073e0dd83d3f01d4085f95d1df76e17000; main CI passed.
- CloudFormation bakata-control-storage CREATE_COMPLETE. The committed storage-template.json is the existing stack's Original template, not a request to create a second bucket. Bucket bakata-control-storage-packagebucket-e2v3ayi3y7c3 in us-east-1: owner-enforced, AES256, versioning Enabled, four public access blocks, non-public policy, TLS required, Project=bakata-control.
- Object transfer rejected with BadDigest; no exact object version existed after rejection. Do not disable checksum, upload base64 as ZIP or substitute a different build. Use standard binary file upload from an authenticated local AWS CLI session. The read-only preflight now accepts --version and checks the exact S3 version, full-object SHA256 and length against the local verified package, with expected bucket owner. A verified object is still not permission to execute a change set.
- Owner revised the total Bakatá AWS budget to USD 30/month, inclusive of Control. bakata-total-monthly filters Project values bakata, Bakata, BakataBBA, bakata-control; ACTUAL absolute USD thresholds 10/20/30 sent to dedicated SNS bakata-budget-alerts. Budget and all thresholds verified; no confirmed SNS subscribers. Alert delivery is pending the owner-provided recipient. Existing sub-budgets unchanged; not additive limits. Untagged costs may be Bakatá or another workload; reconcile before claiming complete coverage. No budget actions or automatic service shutdown.
- Live portal stack, Cognito user, DNS, custom domain and live acceptance remain pending. Both Lightsail hosts unchanged.

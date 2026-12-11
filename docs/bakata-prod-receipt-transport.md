# BCO-04 — Production receipt transport (not activated)

## Read-only AWS inventory, 2026-12-11

Reused bucket `bakata-control-storage-packagebucket-e2v3ayi3y7c3` in account 765761474007. GetBucketVersioning returned Enabled; all four public-access blocks are true; default encryption AES256; BucketOwnerEnforced; bucket policy denies insecure transport. This is not proof of writer exclusivity. No AWS change or test upload was performed.

## Transport

One immutable-success candidate object per request correlation:
`observability/releases/production/receipts/<64-lowercase-hex>.json`.
Validate the BCO-03 closed schema before a single PutObject with IfNoneMatch "*", SHA256 checksum, fixed account owner and SSE-S3. Reject missing version/checksum. A conflict or lost response is reconciliation-required, not automatic replay, another deployment or success. A reader requires an independently pinned VersionId and SHA256 and verifies content length, checksum, exact canonical JSON and the full request binding. No listing or unversioned fallback. Matching data remains verifying.

The caller is responsible for the authenticated dedicated AWS session; injected clients are for offline testing and do not attest host identity. No browser-facing route, host producer, role assumption or workflow changes are included. No reference supplied by the browser, self-reported by an untrusted producer or copied from a mutable latest pointer may authorize admission.

## Least-privilege activation prerequisites

Review exact-key STS session policy shapes from proposed_session_policies, with a dedicated producer and independent reader. Never give the portal PutObject, and never broaden the existing SSM host role or candidate evidence role. Verify the broker identity and exact request binding; deploy a bucket-policy guard for the new receipt prefix enforcing conditional creation and controlling all writers/deletes, since versioning alone does not prevent later versions or deletion. Review cross-role access, bucket policy and retention together; do not overwrite existing TLS/public access controls. Test live policies and negative cases only after explicit approval. Separate trusted reconciliation must establish the exact version and raw digest from independent evidence (including ambiguous writes); transport return values are not proof of deployment.

C1 #586 owns the host adapter; integrate only after the candidate stabilizes. Actual backup/restore provenance, runtime observations, SSM command/run identity, protected workflow and receipt reference publication are still required. This increment is offline, does not install or activate anything and does not touch PROD/TEST.

AWS references: https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html ; https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes-enforce.html ; https://docs.aws.amazon.com/service-authorization/latest/reference/list_amazons3.html .

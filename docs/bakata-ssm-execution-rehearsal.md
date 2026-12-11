# BCO-05 — SSM execution rehearsal

The existing ops-deploy workflow prepares a strict main SHA and pinned BPR artifact. Its prepare job now generates a non-authorizing rehearsal for production only. The rehearsal binds the plan, provenance receipt, target digest, immutable request and exact SSM document version/hash/node. It never calls AWS, assumes a role or issues SendCommand. The protected production job remains non-authorizing, with no OIDC permission. QA remains paused.

Command observation classification is pure and bound to command ID, managed node, document version and step name. Success with response code zero leads only to verifying; failures/timeouts and ambiguous observations require reconciliation. Do not replay a command after a lost response. No raw command output is admitted.

Live execution requires verified GitHub dispatcher and protected workflow claims, scoped IAM, fresh target and host preflight, verified backup and restore, immutable runtime staging, a durable conditional reservation and exact command ID persistence, and the trusted S3 receipt channel. SendCommand lacks an idempotency token: reconcile uncertain sends before any retry. The C1 host adapter and receipt producer remain under separate coordination. Do not interpret a green rehearsal or protected job as actual deployment.

No AWS, PROD, TEST, IAM or activation changes. Existing production approval semantics are unchanged. The payload delivery timeout of 120s is a proposed default; it is separate from the document execution timeout (1800s).
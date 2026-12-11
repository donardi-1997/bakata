# BCO-07 — Persistent production dispatch latch (offline candidate)

The host-side operations lock and BPR durable lease remain mandatory. A separate control-plane latch serializes requests across GitHub runners. Fixed key: observability/releases/production/dispatch-latch.json in the existing Control bucket. First creation requires IfNoneMatch "*"; later transitions require IfMatch on the last verified ETag. Every generation has a distinct nonce; validate schema, checksums, version and exact request hash. No expiry, delete, blind retry or automatic takeover. A 403 or generic 404 is not proof that the object is absent.

States: reserved -> send-intent -> command-recorded -> reconciliation-required. A current claim can cancel only before send-intent; a distinct request/run may then claim the next generation. Once intent exists, a lost response, crash, or ambiguous outcome stays blocked. There is deliberately no release-after-send path yet: implement independent command and runtime/rollback evidence admission before that transition. This candidate does not send commands or authorize deployment, and is not wired to API, workflow or portal. A repeated historical request beyond the last generation also requires durable per-request dispatch history before activation.

Before live use, provision an independently authorized dispatcher with one exact key and conditional-write enforcement, no delete or competing writers, no lifecycle removal of current latch, trusted time and fresh identity. Bootstrap the latch explicitly or establish authoritative absence (S3 may return 403 for absent keys without listing permission); do not broaden portal permissions to solve this. Configure SDK to avoid automatic write retries. Reconcile with C1 host lock, immutable request history and S3 receipt admission. A successful CAS is not a proof of host deployment.

Also align the direct rehearsal engine's preparation binding with the bare hexadecimal digest introduced by #598; external GitHub artifact pins retain sha256: prefix.

No AWS, PROD or TEST changes; no new resources or routes. Full CI and live negative-policy tests remain pending.

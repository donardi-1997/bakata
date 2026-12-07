# BIF-01B — integrated guarded proxy boot

Production handoff source: successful catalog workflow 47883755047, exact
head 1dcfd2dcf63dabbb476c5ae3ad14dab85d7b8579. S3 full-object SHA-256 and
production transferred ZIP hashes matched. Root-only OCI staging passed
SSM 4396017f-b35f-430d-8a14-333286c6743c. Image installation passed
SSM dcfa29da-3d1d-4083-8641-b7c32f3e2fe2. Root-owned receipt
/etc/bakata/research/candidate-images-47883755047.json (0600) records exact
untagged OCI identities, synthetic-only. Prior images and approval untouched.

New exact guarded shape has an empty read-only startup gate mount, fixed
proxy environment, image/entrypoint verification and separate labels.
After the existing DB/reader bootstrap, boot_guarded_proxy verifies the
running shape, exact dual network addresses, three IPv4 routes, no IPv6
default, namespace identity, both DNS guards, host deny rules and absent
8443 listener. Only then publishes the exclusive gate. Checks the listener
binds only the private IP, completes authenticated TLS with fresh client
certificate, and verifies CONNECT denied with ledger still ready.
No grant, reservation, supplier credential or upstream dial.

SSM 4c944b16-ac3e-43c5-9a9b-f14d408d9ef7 passed at exact c8c018ec:
10 tests passed; actual installed images worker 8176f7d5..., database
f459edd2..., proxy 64cbd5e9... booted sequentially on production.
An independent permanent emergency stop was installed before the external
bridge existed and verified before and after the probe, in addition to
normal host deny-only rules. Database healthy, reader bootstrapped, doctor
passed, mTLS verified, both namespace DNS guards verified, no reservation
admitted. Provider calls zero. Exact temporary containers and networks
removed, ordinary scoped deny rules reconciled, temporary PKI/password
removed, independent stop retained for this never-reused bridge identity.
Ledger and gate evidence preserved. Commercial container IDs, start times
and health unchanged. No QA change. Scope path
/var/lib/bakata-research/guarded-boot-audit-c8c018e/state.

This is a successful synthetic integrated boot, not live activation or
a complete production capture. Still required: systemd fixed one-shot
controller and independent interruption/late-create reconciliation, actual
reader identity authentication, explicit live grant and bounded catalog
capture. Do not reuse rehearsal scope, sentinel provider address or
gate; do not remove its retained emergency stop just to retry.

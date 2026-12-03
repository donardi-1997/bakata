# QA recovery, extended catalog and Mercado Pago preparation

Scope: bakata-qa-2gb only. Independent of PR #151/BQA-08; branch based on PR #150, not main. Nothing in this change activates runtime changes or payments.

## Recovery gate — BLOCKED live

2026-12-03 inventory SSM 24b11d3b-be3b-4878-95a1-0510fe179730: base 6f4768d, guard and flag overlays, 50 GiB reported free disk, 1065 MiB available memory, 2047 MiB unused swap. WordPress and MariaDB healthy/running, two named QA volumes. The backup execution request was blocked by a tool security control before an SSM command receipt was returned. No new backup or restoration is claimed. Do not bypass the control; use the approved operator recovery process.

Requirements for an integral application recovery:
- Identify QA managed node and fixed runtime, guard and feature flag; acquire the existing deployment lock. Announce maintenance and prevent concurrent QA writes for a consistent DB/file point in time.
- Use the approved private backup mechanism for the logical MariaDB dump, full persistent WordPress volume, actual runtime code overlays and pinned fixtures, and QA-only host configuration. Keep sensitive configuration and private keys protected; never copy them into Git, reports, chat or CI. No production data.
- Manifest schema bakata-qa-recovery-v1, target bakata-qa-2gb, environment staging, full base_runtime and guard_blob Git SHAs; artifacts map with filename, positive bytes and SHA256 (see verifier). Four required archives: database.sql.gz, wordpress-volume.tar.gz, runtime.tar.gz, qa-host-config.tar.gz. The verifier checks file integrity only; a matching hash is not evidence of consistency, authenticity or successful restore.
- Verify in a disposable isolated restore target (separate volumes, no public ports, no network egress), using approved pinned images. Compare database schema/table counts and content checks, verify restored files and actual overlays, then boot restored application in isolation with test credentials, confirm expected synthetic SKUs, staging/noindex, blocked mail/payment/outbound, and zero orders. Do not overwrite live QA volumes or DNS. Verify QA resumed and record measured RPO/RTO. Avoid running both full stacks simultaneously on a 2GB host; schedule maintenance or approve additional capacity. Cleanup only explicitly created drill resources. 
- Local-only copy does not protect against host loss; encrypted off-host retention, access policy and recovery test remain distinct approvals. Do not automatically copy credential-bearing archives to an existing production bucket.
- No catalog mutation or payment exception before verified recovery point.

## Extended catalog — offline candidate

Generate a fresh local output directory:
```bash
python3 scripts/bqi-lightsail-catalog-plan.py --output ./qa-extended-fixture
```
12 parent SKUs, 4 categories, 2 variants, 12 deterministic local PNG abstract swatches, discount/low-stock/out-of-stock coverage. No product import, external image retrieval, real supplier or actual payment. Keep original three products and identifiers 10,11,12 unchanged in the existing baseline; extended catalog requires separate approved import and new acceptance profile. The baseline browser runner assumes three products, fixed price/search counts and synthetic session keys; do not overwrite that evidence or broaden the guard. The extended plan deliberately has no live importer. Future importer must be idempotent by exact QA SKU, refuse collisions/non-QA entities, preserve baseline IDs, use WooCommerce CRUD and local media, log sanitized counts and verify post-import with an extended test runner. Variable parent stock is derived from variant stock, not the simple-stock field.

## BQA-06 Mercado Pago sandbox — preparation only

Official WooCommerce testing guide: https://www.mercadopago.com.co/developers/es/docs/woocommerce/integration-test
Checkout Pro: https://www.mercadopago.com.co/developers/es/docs/woocommerce/payments-configuration/checkout-pro
Webhooks: https://www.mercadopago.com.co/developers/es/docs/checkout-pro-orders/resources/notifications/webhooks

User already reports two Colombian test accounts; verify seller and buyer are distinct in the provider UI, not by exporting credentials. Select the actual plugin/application test environment using the provider UI and confirm plugin version, compatibility and provenance before installation. Do not infer test credentials from a token prefix alone. Keep production account, secrets and DNS untouched.

Phase P0: offline contract/mocks, identify exact plugin network calls, checkout routes, callback and webhook implementation. Use only synthetic values. No plugin installed/activated by this PR.
Phase P1: after tested recovery, explicit owner approval of exact QA-only sandbox scope, plugin digest, test account and expiry. Define narrow outbound proxy policy with TLS and destination/route validation; do not connect WordPress generally to the internet. Preserve default deny, mail and supplier blocks, do not permit arbitrary checkout mutations. Review incoming notification delivery separately: QA is behind Basic Auth, so do not open all QA or share the password with provider. Initially simulate authenticated signed notifications offline; any real sandbox callback requires exact path, signature and replay validation, separate approval. No production webhook.
Phase P2: test only the approved synthetic SKU/account and bounded test transactions. Keep an isolated order namespace/fixture; record before/after order and stock counts. No real cards or money. Never share test access token, public/private account credentials, headers or payment data in logs/chat. Confirm provider test status in dashboard and evidence from WooCommerce.
Phase P3: restore deny-only after test, verify no real transactions or provider/fulfillment calls, reconcile synthetic orders and stock. Keep evidence and rollback; do not automatically delete records.

Acceptance matrix (all pending): approved, rejected, pending, abandoned/return, duplicate delivery, invalid signature, replay, mismatched amount/currency/reference, delayed or out-of-order notification, network timeout/retry, provider unavailable, stop/rollback. Each case verifies expected order state, stock and exactly-once side effects; invalid messages must not change orders. Reconcile authoritative provider status rather than trusting browser return. No claim of live sandbox readiness.

Offline verification: python3 scripts/bqi-lightsail-recovery-catalog-test.py. No main merge or deployment.

## Phase 2 — disposable runtime acceptance candidate

The new `scripts/bqi-lightsail-catalog-import-ci.php` is intentionally restricted to the disposable localhost WordPress/WooCommerce stack, with both fixture opt-ins. It refuses real QA and production URLs, non-fixture products/attachments, SKU/category collisions, drift, orders and invalid image bytes before importing. It reads the generated fixture using a read-only mount, validates against the committed source, and uses WooCommerce CRUD, local media and term metadata. The runtime CI job imports twice and compares stable identity digests and zero creations on the second run. It also exercises the existing disposable backup/restore drill (distinct from the real QA recovery gate). Public pinned package setup uses network downloads, not payment or AWS calls. No live importer, checkout exception or QA recovery is authorized by the local drill.

`scripts/bqi-lightsail-qa-import-preflight.py` is an offline-only model, not a WordPress importer. With synthetic inventory it checks historical baseline IDs 10–12, plans missing synthetic SKUs, and rejects ownership collisions and product drift on a simulated repeat. Its CLI always exits BLOCKED and it neither reads real QA nor verifies recovery. Before any live implementation, independently inspect the current baseline, validate categories and media as well as product/variation state, design atomic recovery and secure recovery-evidence binding, and test the actual WooCommerce mutations. Historical IDs alone are not current-state evidence.

The disposable WooCommerce fixture additionally seeds three marked baseline products, imports the extended fixture twice, compares the seeded IDs across both receipts, and tests image/category drift and an unowned collision. The fixture IDs are allocated by the disposable installation and are not evidence of QA's current IDs. Its importer remains hard-restricted to localhost CI and cannot be used as a live QA importer; it does not validate the real baseline or recovery evidence.

The offline `bqi-lightsail-recovery-attestation.mjs` prototype checks an Ed25519-signed, time-limited assertion bound to the QA target, isolated-restore and availability claims, manifest digest and importer digest. Tests use generated fixture keys only. **A valid signature proves only that the holder of a pinned key signed those claims; it does not itself verify the backup, restore or operator authority.** No real trust anchor is provisioned, no authorized evidence exists, and its CLI always exits BLOCKED. It is not connected to a live importer and cannot authorize mutations. Operator-approved key management, actual evidence verification, and a tested QA adapter are still required.

## Mercado Pago phase P0 refinement (2026-12-03)

Reuse the existing evaluation in [payments-colombia.md](payments-colombia.md): official candidate 8.11.0, expected ZIP SHA-256 07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989, declared WC tested up to 11.0.1 versus actual 11.3.1. Do not re-install or treat inert plugin smoke as a payment test. Official directory currently lists 8.11.0 (https://es.wordpress.org/plugins/woocommerce-mercadopago/). WooCommerce Checkout Pro test procedure requires distinct test seller/buyer accounts (https://www.mercadopago.com.co/developers/es/docs/woocommerce/integration-test); general integration variants differ, so use the WooCommerce-specific guide. A test token can begin APP_USR (https://www.mercadopago.com.co/developers/es/docs/checkout-pro-preferences/test-accounts); never infer mode from token prefix. The pinned plugin README reports sandbox notification limitations; prefer provider status reconciliation and treat real notification acceptance as separate. Reuse the existing pure PaymentPreview tests in CI instead of implementing a competing webhook. No credentials, API calls or sandbox orders. Remaining: inspect exact ZIP/network and callback contracts, security review, verified real QA recovery, owner-scoped sandbox activation. 

### Pinned Mercado Pago package verifier

The Colombia WordPress directory lists 8.11.0 (2026-12-02 changelog), including a staged Checkout Pro experience in block checkout. That is not a guarantee of the feature being available on the test seller account or compatibility with WC 11.3.1. Source: https://co.wordpress.org/plugins/woocommerce-mercadopago/ . The exact ZIP remains the previously reviewed candidate. The public ZIP could not be retrieved by the current inspection tool; no fresh real ZIP integrity result is claimed.

Run locally against the previously reviewed archive: `python3 scripts/bqi-lightsail-mp-artifact.py PATH_TO_ZIP`. CLI pins the SHA256 from payments-colombia.md; rejects unexpected author/version/tested-WC header, unsafe/duplicate archive paths, special entries and excessive size, verifies CRC without extraction. The JSON receipt is INTEGRITY_ONLY, installation_authorized=false. Synthetic positive and negative tests do not prove the actual package matches, vendor provenance or runtime security. Any digest/header drift needs a fresh review, not an override. No package installation, credentials, payment, webhook or network access by the verifier.

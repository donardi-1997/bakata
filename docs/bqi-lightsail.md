# BQI Lightsail — selected QA architecture

Owner selected Lightsail instead of EC2. Existing QA host bakata-qa-2gb,
us-east-1a, 2 GiB RAM, 2 GiB swap, 60 GB disk, fixed IPv4 34.197.184.42,
SSM mi-0a10430256ad6f22d and independent BakataQaSSMRole. Base USD 12/month
even stopped. DNS qa.bakata.store, Let's Encrypt and Basic Auth verified;
HTTP 301 and unauthenticated HTTPS 401. No application containers started.

This directory is a **candidate**, not an activation. The EC2 BQI workflows
are historical alternative designs; do not dispatch them for this host.
No CloudFormation, EC2, new OIDC role or extra infrastructure required by
this offline validation. Do not merge RC2 into main merely to test QA:
main currently auto-deploys to the existing Lightsail store.

## Gates

1. Security/owner approval of exact runtime digests (including remaining
   WordPress findings and third-party MariaDB), WP-CLI build and WooCommerce
   11.3.1 artifact checksum. Record provenance and risk acceptance; do not
   imply a clean scan or approve automatically. No production data.
2. Verify exact candidate SHA and CI. Host-only staging, secrets root-only;
   WooCommerce ZIP prepared on host with verified checksum and mounted
   read-only for disposable CLI. No CLI external network. Do not run the
   original bootstrap.sh unmodified: it expects download access and may
   require file modification permissions; adapt installation offline and
   verify versions and synthetic empty database before exposing the proxy.
3. Check subnet against host routes. No Docker published ports. Host Nginx
   connects directly to fixed internal container address 172.29.240.10.
   Internal bridge permits host-to-container communication by design;
   runtime test still required on this Docker version. Validate no external
   routes/metadata access and host service access boundaries. Keep HTTPS
   holding page until both positive and negative tests pass.
4. Verify runtime HTTP/mail blocks, no checkout submission, REST writes
   denied, no provider plugins, staging and noindex. No real credentials,
   checkout, webhooks or external provider traffic. Before any sandbox
   exception, review and test endpoint-specific allowlists and auth.
5. Test authenticated homepage/shop/cart, login and independent backup
   restore. Add a restricted SSM document and OIDC workflow only after
   local deployment and rollback are proven. Existing SSM role explicitly
   denies Parameter Store reads; do not reuse production secrets/roles.
6. Retain Lightsail recovery access. Do not run legacy EC2 lifecycle
   workflows. Adapt backup/stop procedures to Lightsail and review costs.

Offline workflow checks resolved Compose and negative mutations, not
runtime isolation, payment compatibility, actual restore or security approval.

## Offline bootstrap preparation

On 2026-12-02 SSM command be30ed50-f31a-45a3-835d-b5bd7bf6d8c7 fetched WooCommerce 11.3.1 from downloads.wordpress.org. All file SHA-256 checksums matched the publisher manifest and ZIP structure/version passed (6,351 entries). Observed archive SHA-256: `1502600c738840f7f9ebfa2f11e1aaff087221a5fc5a2006c51be2d874ae2a09`. Both artifacts are staged under /opt/bakata-qa/fixtures. This establishes integrity against the fetched manifest, not independent signature/provenance approval. `scripts/bqi-lightsail-bootstrap.sh` is a first-install candidate: requires explicit root-only QA approval scoped to exact SHA, target, all images and ZIP; verifies artifacts again; never generates approval. It retains the holding page, creates only fresh synthetic volumes, and stops the candidate on failure. No production merge or proxy cutover. Static tests do not prove runtime correctness. Remaining: approval, live network checks and bootstrap, recovery/backup, authenticated application acceptance, and QA-only SSM deploy workflow.

The first-install candidate additionally pins the official Mercado Pago for
WooCommerce 8.11.0 archive at SHA-256
`07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989`.
The ZIP is not committed: stage it as
`/opt/bakata-qa/fixtures/woocommerce-mercadopago.8.11.0.zip`, root-owned and
not group/world-writable. The out-of-band root-only approval must contain the
same `mercadopago_sha256`; bootstrap rejects mismatches, checks ZIP paths and
version, installs and activates it only in the fresh QA volume, and never
provisions payment credentials. CI downloads from the pinned official
WordPress.org release URL and verifies the same digest. This is a hash pin,
not an independent publisher signature. The bootstrap has not been run against
the live QA database; its default QA Guard still fails closed with payments
disabled until a separate, reviewed sandbox configuration is supplied.

The QA host bootstrap installs `bakata-lightsail-qa-wp-cron.timer`, which invokes
`wp-cron.php` directly every five minutes as `www-data` inside the single
WordPress container labeled for the `bakata-lightsail-qa` Compose project. The
runner fails closed unless WordPress reports environment `staging` and
`https://qa.bakata.store`. This is separate from the Mercado Pago plugin's
`_mp_cron_sync_mode`: the plugin's pending-payment reconciliation must also be
enabled explicitly. The timer runs ordinary due WordPress/Action Scheduler
events; it does not open egress, bypass Basic Auth, or enable mail/dispatch.

## Browser E2E wave 2 — proposed cart guard adjustment

Second operator report: 30 PASS, 6 FAIL, 2 BLOCKED. Five POST requests to `/wp-json/wc/store/v1/cart/update-item` returned 403 across 320/375/768/1024/1440 px. Native initial add and filled cart rendering succeeded; 25 axe audits reported zero violations. Candidate permits exact POST update-item/remove-item routes only when WordPress reports staging; does not replace WooCommerce native permission or nonce validation. Native add remains unchanged. All other REST write methods/routes remain denied, including checkout, batch, orders, users, settings and providers. Existing mail, payment and outbound HTTP blocks remain. The checkout read-only redirect to cart needs separate session/fixture diagnosis. Offline contracts do not establish session isolation or live request success; require review and a QA-only guarded deployment with rollback, session/nonce negative probes and re-run of browser E2E. No production approval or payment authorization. Existing GET semantics unchanged; investigate whether Store API checkout GET creates draft orders before enabling checkout acceptance.

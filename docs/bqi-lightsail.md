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

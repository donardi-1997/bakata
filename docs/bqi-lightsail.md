# BQI Lightsail — selected QA architecture

**Integration status (2026-12-06):** the QA callback/sandbox code was merged as
repository code through PR #172 (`09e0044`) and consolidated by PR #181
(`9772c8d`), both ancestors of `main` `88e3016`. This does **not** prove that the
candidate is installed on the active QA host or authorize a QA/production
change. `main` CI is validation-only; payment, restore and deployment acceptance
remain **NO-GO**. Treat
[`integration-status-2026-12-05.md`](integration-status-2026-12-05.md) as a
historical snapshot, not a current inventory.

PR #172 adds the signed callback/inbox boundary and separate default-off
sandbox/refund gates. Offline and CI checks do not prove Checkout Blocks + HPOS
compatibility at the deployed WooCommerce version, a configured preference
callback, or provider-to-Woo reconciliation. QA runtime and callback still
require owner/OC-1 acceptance; this document authorizes no provider request or
QA change.

Owner selected Lightsail instead of EC2. Existing QA host bakata-qa-2gb,
us-east-1a, 2 GiB RAM, 2 GiB swap, 60 GB disk, fixed IPv4 34.197.184.42,
SSM mi-0a10430256ad6f22d and independent BakataQaSSMRole. Base USD 12/month
even stopped. DNS qa.bakata.store, Let's Encrypt and Basic Auth verified;
HTTP 301 and unauthenticated HTTPS 401. The initial offline-candidate snapshot
had no application containers; the pre-existing QA runtime is tracked
separately below and was not replaced by this candidate.

The repository content is a **recovery candidate**, not an activation. The EC2
BQI workflows are historical alternative designs; do not dispatch them for this
host. No CloudFormation, EC2, new OIDC role or extra infrastructure was required
by the offline validation. The historical `deploy_dev` job was removed from
`main` in #163; code merges now trigger CI validation, not an automatic
Lightsail deployment. QA operations remain separately authorized and gated.

## Existing QA sandbox egress

The existing QA WordPress container previously used only the internal
`bakata-lightsail-qa_qa_private` bridge. On 2026-12-04, after confirming that
the already-authorized `bakata-qa-egress` bridge existed but had no members,
that existing network was attached to **WordPress only** with gateway priority
1. No network was created. WordPress then resolved `api.mercadopago.com` and
the credential configured in the plugin returned HTTP 200 for `/users/me`,
identifying test seller `3898725550` with the `test_user` tag. MariaDB remained
on the internal bridge and could not resolve the provider host.

The reproducible Compose declares `bakata-qa-egress` as an external network;
it must already exist and the bootstrap fails closed if it does not. Only
WordPress joins it; MariaDB and the one-shot CLI remain on `qa_private`. This
is network-layer outbound connectivity, not a provider-host firewall. A host
`DOCKER-USER` guard blocks IPv4 `169.254.0.0/16` in both directions for only
the pre-existing QA egress bridge, including cloud metadata/link-local
services; public provider HTTPS remains available. The guard is an idempotent
root-owned systemd oneshot ordered after Docker and tied to Docker restarts.
MariaDB and CLI are not attached to the egress bridge. The active runtime QA
Guard was observed to allow WordPress HTTPS requests to
`api.mercadopago.com:443` only with TLS verification and redirects disabled,
and to block other WordPress HTTP and mail. At the time of the initial egress
recreation its source differed from this candidate tree. That mismatch and the
payment gate were reviewed and reconciled in PR #156 before the later
guard-specific rollout recorded below; this does not approve first-install
bootstrap or production use. The external network adds no AWS resource or
recurring charge. A rollback is
`docker network disconnect bakata-qa-egress bakata-lightsail-qa-wordpress-1`;
the pre-change Compose and container/network inspection are root-only under
`/var/backups/bakata-qa/mp-egress-20261204T200555Z`.
The host-filter baseline and Docker/network inspection are separately backed
up root-only under `/var/backups/bakata-qa/mp-egress-guard-20261204T2044Z`.
Firewall-only rollback removes the two exact `DOCKER-USER` rules and disables
`bakata-qa-metadata-egress-guard.service`; it must not flush Docker or host
firewall rules.

### Controlled runtime probe — 2026-12-04

The exact worktree Compose file resolved through `scripts/bqi-lightsail-validate.py`.
A separate disposable Compose project using the pinned WordPress image was
created on the two **existing** bridges and removed again. It used a tmpfs for
the image's declared document-root volume, no persistent mounts, no ports, and
the authorized egress bridge at gateway priority 1. The probe resolved the
provider API, completed a TLS-verified request (redirects disabled; anonymous
API returned 403), and could not open TCP to `169.254.169.254:80`. The host
metadata guard is installed, enabled and active; repeat invocation preserved
exactly one inbound and one outbound link-local rule. Active WordPress and
MariaDB were not restarted or recreated; MariaDB remains only on `qa_private`.

### Persistencia tras recreación controlada — 2026-12-04 22:58 UTC

La inspección del runtime encontró que WordPress estaba conectado manualmente a
`bakata-qa-egress`, pero el Compose desplegado en `/opt/bakata-qa/candidate`
todavía no declaraba esa red; una recreación habría perdido el acceso. Se
sincronizó solo `compose.yaml` con la definición ya versionada en este PR. El
Compose resuelto, incluyendo el perfil `bootstrap`, confirma que WordPress usa
`qa_private` y la red externa existente con `gw_priority: 1`, mientras MariaDB
y CLI usan exclusivamente `qa_private`. No se creó ninguna red.

Con `/run/lock/bakata-lightsail-qa.lock` adquirido, se guardaron Compose e
inspecciones sanitizadas root-only en
`/var/backups/bakata-qa/compose-egress-recreate-20261204T225830Z` (directorio
`0700`, archivos `0600`). Se recreó solo WordPress: su volumen nombrado se
conservó, el ID de MariaDB no cambió y el ID de `bakata-qa-egress` permaneció
igual; después, la red seguía conectada solo a WordPress con prioridad 1.
El SHA-256 Linux del Compose runtime coincide con el contenido normalizado del
archivo versionado en el PR:
`a5b7af7f9bdd315c5019c0518870f89818902e00dd8da19388020dde7a8adc18`.

Después de la recreación, WordPress resolvió y completó por HTTPS una llamada
autenticada a `/users/me` mediante la API HTTP de WP (`redirection=0`,
`sslverify=true`): HTTP 200, vendedor `3898725550`, `site_id=MCO`,
`test_user=true`; el ID de aplicación configurado coincide con
`6096362535288103`. La conexión TCP a `169.254.169.254:80` siguió bloqueada,
`bakata-qa-metadata-egress-guard.service` y el timer de WP-Cron continuaron
activos y la portada QA siguió devolviendo 401 sin Basic Auth. Los fallos de
preflight previos ejercitaron el rollback automático: se restauró el Compose
anterior y se preservó la conexión manual; no se recreó ni modificó MariaDB.
Esta prueba valida persistencia del egress, no el bootstrap de primera
instalación ni un rollback completo de despliegue/datos. El Addendum 9 del
informe de aceptación registra la revisión, versionado y despliegue posterior
del QA Guard, con sus límites y pruebas de rollback.

The full first-install bootstrap is still **not executed**: it is intentionally
limited to a fresh empty host with a source-SHA-specific root approval, and the
active QA instance has live state. Do not treat the disposable network probe as
a complete application deployment or data-restore rehearsal. The runtime QA
Guard was reconciled to the versioned source in PR #156 and deployed only to
the existing QA instance under the host lock. This guard-only rollout did not
run first-install bootstrap, migrate data, or alter MariaDB. The runtime
approval flag defaults to `0`, is injected only into WordPress (not CLI), and
must be explicitly supplied as `BQI_QA_MP_SANDBOX_APPROVED=1` for an approved
QA recreation. The versioned `bqi-mp-sandbox-v1` policy also requires the exact
staging site, the fixed policy identifier, `test_user`, the expected application,
test mode enabled, and a syntactically valid token from the test-token option
that is not identical to the production-token option. Mercado Pago test tokens
may also use the `APP_USR-` prefix; the selected option and independent mode
settings, not the prefix alone, distinguish the sandbox credential.
Only the reviewed HTTPS Checkout Pro preference and read-only seller/payment/
merchant-order API paths can egress, with the test bearer token, TLS verification
and redirects disabled. Checkout is limited to the three QA synthetic SKUs,
integer quantity 1–3, COP and a 300,000 COP order cap. Approval remains disabled
by default; this candidate policy is not deployed or an authorization to enable
payments. Removing the flag or policy identifier fails closed. See
`docs/mercado-pago-qa-policy-and-relay-2026-12-05.md` for offline contracts and
the callback/relay block.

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
   runtime test still required on this Docker version. WordPress alone uses
   the pre-existing external `bakata-qa-egress` bridge for approved sandbox
   API calls; MariaDB and CLI have no egress. Verify metadata remains
   unreachable, the QA Guard blocks non-provider HTTP/mail, and host service
   access boundaries. Keep HTTPS holding page until both positive and
   negative tests pass.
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

Offline workflow checks resolve Compose and negative mutations. The disposable
network probe and controlled active-WordPress recreation above establish
egress, metadata isolation and persistence, but not full application
isolation, payment compatibility, actual data restore or security approval.

## Offline bootstrap preparation

On 2026-12-02 SSM command be30ed50-f31a-45a3-835d-b5bd7bf6d8c7 fetched WooCommerce 11.3.1 from downloads.wordpress.org. All file SHA-256 checksums matched the publisher manifest and ZIP structure/version passed (6,351 entries). Observed archive SHA-256: `1502600c738840f7f9ebfa2f11e1aaff087221a5fc5a2006c51be2d874ae2a09`. Both artifacts are staged under /opt/bakata-qa/fixtures. This establishes integrity against the fetched manifest, not independent signature/provenance approval. `scripts/bqi-lightsail-bootstrap.sh` is a first-install candidate: requires explicit root-only QA approval scoped to exact SHA, target, all images and ZIP; verifies artifacts again; never generates approval. It retains the holding page, creates only fresh synthetic volumes, and stops the candidate on failure. No production merge or proxy cutover. Static tests do not prove runtime correctness. The focused egress/metadata probe passed as recorded above; remaining: approval, full bootstrap and rollback/data-restore rehearsal, authenticated application acceptance, and QA-only SSM deploy workflow.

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

## Reusable active-QA Compose lifecycle

For the already-running QA host, use only the versioned lifecycle entry point:

```sh
sudo /opt/bakata-qa/candidate/scripts/bqi-lightsail-compose.sh preflight
sudo /opt/bakata-qa/candidate/scripts/bqi-lightsail-compose.sh deploy
sudo /opt/bakata-qa/candidate/scripts/bqi-lightsail-compose.sh rollback /var/backups/bakata-qa/<backup-dir>
```

`deploy` runs the same preflight, creates and validates a fresh root-only
rollback snapshot, and then recreates only WordPress. `rollback` uses the same
Compose/environment/profile/hash checks, restores the snapshot and recreates
WordPress with sandbox and webhook approvals explicitly `0`. `deploy` supplies
sandbox approval `1` only to WordPress. Webhook approval remains `0` unless the
operator passes `--enable-webhook`; that one-shot flag cannot be stored in
`store.env`, the webhook secret is withheld from WordPress unless enabled, and
rollback always disables it. When enabled, the external webhook secret must be
present in root-only `store.env` and satisfy the validator's 32–4096-byte bound.
Every Compose process gets an isolated
`env -i`, including `QA_FIXTURES_DIR=/opt/bakata-qa/fixtures`; no operator
exports or `store.env` approval flag are required. Do not invoke ad hoc
`docker compose` lifecycle commands for this active QA project.

Only after separate written approval, replace the ordinary `deploy` command
with `deploy --enable-webhook`; never run both commands as a sequence.

The preflight is read-only. It rejects missing/unsafe paths, wrong permissions,
missing Compose variables, unexpected services/profiles/images/mounts or
hashes, duplicate/missing external egress, DB/CLI attachment to egress,
unprotected Basic Auth, reachable metadata, changed DB/container/volume scope,
and a host route overlapping the private QA subnet other than its exact
Docker bridge route. Current deployment and a real rollback/redeploy passed;
this does not replace first-install bootstrap, payment restoration, or
independent backup/data-restore testing. See Addenda 10–12 in the acceptance
matrix for root-only evidence paths and the remaining browser, notification,
and payment-state blockers. The 2026-12-05 02:33 UTC read-only preflight again
confirmed the versioned Compose digest, one WordPress attachment to the
pre-existing egress bridge at gateway priority 1, MariaDB isolation, DNS
isolation from MariaDB, and active metadata filtering. The same acceptance
addendum records the bounded native cart-removal duplicate/retry result and
Checkout Pro rejection/contingency states; it does not authorize a callback
exception, first-install bootstrap, or data restore.

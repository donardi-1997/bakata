# Commerce C1 implementation — 2026-12-10

> **Histórico.** El proxy está instalado y en uso: [production.md](production.md) y [commerce-c1-prod-http-parity-2026-12-11.md](commerce-c1-prod-http-parity-2026-12-11.md).

Status: candidate, not deployed. Operator explicitly approved PROD installation;
technical gates (Full CI of exact SHA, A1 review and topology/persistence tests)
remain mandatory. The MP payment gateway, Intelligence, scheduler and TEST stay
excluded; Mercado Pago is only an exact CONNECT destination for reviewed reads.

## Implemented

* `services/commerce-proxy`: pinned base/packages, Squid HTTPS CONNECT with
  identity and exact dual-provider allowlist (`api.dropi.co`, `api.mercadopago.com`)
  on 443, dedicated loopback Unbound, DNS controller and one atomic expiring nft
  IPv4 set per provider, default-deny namespace.
* Internal WP app network, exclusive gateway outbound network; no host ports.
* Health/rotating sanitized logs; scoped idempotent lifecycle and unit template.
* `Bakata\Core\Commerce\CatalogProxy`: opt-in through external config constant,
  real TLS-verified cURL, no redirect/bypass/fallback, catalog route policy,
  capability check and bounded request/response. Nothing enables it by default.

## Evidence (scoped, not a deployment certificate)

BCI fast: 47 PASS / 5 Windows-specific SKIP / 0 FAIL before HTTP module addition;
must rerun against final SHA. Compose config PASS. Build succeeded.

Real kernel sandbox (`--network none`, NET_ADMIN):
`PASS`, real nft guard, duplicate installation, atomic replacement,
one-second kernel expiry, private rejection and empty-set fail-closed.
No host firewall was modified.

Real WP HTTP API sandbox (new scope, standalone Core module, synthetic provider,
no Dropify credentials or provider calls):

```
wp_http_valid_despite_vendor_sslverify_false: 200 provider-A
wp_http_order_denied: commerce_proxy_denied
wp_http_anonymous_denied: commerce_proxy_denied
wp_http_dns_rotation: 200 provider-B
wp_http_proxy_restart: 200 provider-B
wp_http_invalid_provider_tls_denied: commerce_proxy_transport
wp_http_proxy_down_no_fallback: commerce_proxy_transport
PASS_SCOPED_WORDPRESS_HTTP_SQUID_TLS
cleanup=true; production_touched=false; test_touched=false
```

Raw receipts/harness retained in operator custody:
`2026-12-10/permanent-egress/wordpress-http-run-receipt.json`,
`wordpress-http-sandbox.py`, `squid-tls-proof.py`.
This uses real WP core bootstrap and `wp_remote_get`, NOT the complete installed
Dropify plugin or its filters. The raw fixture's inherited `limits` text saying
no WP HTTP API test is stale; `wp_bootstrapped=true` and the explicit scope
identify what ran. No claim of authentication or end-to-end gateway policy
from that separate Squid fixture.

Earlier Requests test discovered the `verify=false` post-hook override. Failed
receipt retained; corrected Requests option-normalization fixture passed.
The Core candidate avoids this path by providing a bounded direct cURL
response through `pre_http_request`; TLS flags cannot be overwritten by the
vendor's HTTP arguments.

## Open gates — do not install yet

* Complete gateway topology test with proxy authentication, Unbound/controller
  failure, expiring IP sets, recovery, actual container restart and no WP route.
* Docker daemon/host cold boot, idempotent install/uninstall/rollback and unit
  installation, secret creation/permissions with exact hash manifest.
* A4 route/method/header compatibility and category #545/#547 consolidation.
* Provider CA lifecycle and review of explicit upstream resolver IPs.
* Independent A1 review; Full CI of exact commit. No merge/activation implied.
* AS18 cause/effects remain unproven. No containment installed by this change.

## Follow-up evidence and limits

Full gateway topology (`topology-sandbox-result.json`, image
`sha256:` + last recorded ID, all networks internal, synthetic provider):
authenticated CONNECT 200; wrong identity and **no credential** both 407;
WordPress-side client only on the internal app network; container restart
recovered; 8 MiB control stream complete; with the resolver stopped, the
kernel set emptied, the active stream was cut (timeout, kernel drop counter
increased) and service recovered after the resolver resumed; killing the
Squid daemon made PID1 exit nonzero so systemd can restart it.
Raw evidence: `2026-12-10/permanent-egress/topology-sandbox-result.json`.

Known gaps before production: the topology test is **intermittently** failing
at readiness with a controller-side DNS `LifetimeTimeout` even though exec
queries to the same Unbound answer. Root cause is not established. Every
observed failure was fail-closed (no egress), and the latest complete run
passed, but restart persistence is not yet stable enough to claim. Docker
daemon/host cold boot, real secret issuance, complete install/uninstall
receipt and A4 integration remain unproven. Operator authorized PROD, but
the repository rule requires exact-SHA Full CI and these gates first.

## Actualización 2026-12-15

El gateway C1 se instaló en el PROD real de 4 GB (Lightsail `bakata-prod-4gb`,
nodo SSM `mi-00a0a0f9c8820db5c`) mediante `install_gateway.py` (stage 1):
imagen construida del SHA `78096f17` (`sha256:0e52b9ba708e…`), unidad
`bakata-commerce-proxy.service` activa y sana, redes `bakata-commerce-app`
(internal, 172.30.246.0/28) y `bakata-commerce-outbound`. WordPress **no** fue
modificado.

Decisión arquitectónica de GPT-6.2 Sol: opción D. Se mantiene el runtime
`bakata-cutover-*`, se reconcilia el paquete de Control con ese perfil y se
completa C1 con transporte HTTPS autenticado para Dropi y Mercado Pago (lecturas
revisadas), con política por proveedor en `CatalogProxy`. La integración del
cliente en WordPress (stage 2), la ventana de despliegue y la renovación PKI
siguen pendientes.

# Bakatá commerce proxy (C1)

> Running in production as `bakata-commerce-proxy-gateway-1`; see `docs/production.md`. The text below was written when it was a candidate: its design applies, its "not deployed" statements do not.

This independent namespace contains Squid, Unbound and nftables. It does not
import Intelligence code, credentials, networks or rules. Only
`CONNECT api.dropi.co:443` and `CONNECT api.mercadopago.com:443` with the
`wordpress` proxy identity are allowed, each backed by its own expiring nft set.
No public port is published. WordPress joins only the **internal** app network
at `172.30.246.3`; the gateway is `.2`. Overlap checks are mandatory.

## What the gateway does and does not limit

The gateway authorizes the `CONNECT` destination (exact host, port 443, the
WordPress credential). It does not see methods or paths inside the TLS tunnel.
Route limits (Dropi, Mercado Pago and the WhatsApp Graph calls for the configured
phone number and business account) are enforced by `CatalogProxy` in WordPress.
A compromised WordPress holding the proxy credential could reach other routes of
an allowed host, with whatever token it has. Accepted by the owner for
`graph.facebook.com`, as for the other providers.

## Build and safety

```sh
docker build --pull=false -t bakata-commerce-proxy:c1 services/commerce-proxy
python scripts/test_bci_commerce_proxy.py -v
docker run --rm --network none --cap-add NET_ADMIN \
  --entrypoint /usr/bin/python3 \
  --mount type=bind,source="$PWD/services/commerce-proxy",target=/opt/commerce,readonly \
  bakata-commerce-proxy:c1 /opt/commerce/test_kernel.py
```

The base is digest-pinned. Squid, Unbound, nftables, dnspython and OpenSSL
versions are pinned; `/opt-packages.lock` captures all installed dependencies.
Rebuilds still require a new image digest and review (APT transitives may change).
Do not deploy a tag. Record the built image ID, archive SHA and package list;
transport the verified archive using existing infrastructure, not new AWS.

Secrets are externally provisioned, never committed:

* `proxy.pem`, `proxy.key`: proxy server certificate and key for
  `bakata-commerce-proxy`; independent commercial CA.
* `proxy-users`: NCSA-compatible password hash for user `wordpress`.
* Client trust CA and proxy credential: mounted into WordPress separately,
  readable only by its PHP identity and operator. No provider key in proxy.

Proxy TLS authenticates the proxy; Basic authentication runs **inside** TLS.
No interception/SSL-bump. TLS peer and hostname verification of both providers
must be enforced by the WP adapter even when the vendor passes
`sslverify=false`.
The initial Requests test exposed that `curl.before_send` alone is insufficient:
Requests subsequently reapplies `verify=false`. Do not enable WP integration
until option normalization and final transport are tested together.

Unbound is loopback-only, forwards to exactly `1.1.1.1`/`1.0.0.1` (these
upstreams require explicit review for the installation environment). It does not
claim DNSSEC validation in this candidate. The DNS controller publishes only
reviewed provider A answers after public-IP validation AND atomic nft set
replacement, one set per provider. AAAA returns no address. Invalid/mixed
private answers fail closed. Minimum chain TTL bounds kernel element expiry; DNS
failures immediately empty the affected set. Even a crashed controller cannot
extend kernel TTL. Expired connections already established may last up to
Squid's five-minute client lifetime.

## Lifecycle / rollback

`manage.py install|uninstall|status` requires exact reviewed SHA, immutable image,
WordPress container, external secrets directory and evidence directory.
Installation refuses WP attached to any non-internal network, snapshots network
identity/config hash once, starts gateway without rebuilding/pulling, checks
the kernel guard and then connects WP. It **does not yet install HTTP integration
or the systemd unit**. The unit template owns foreground Compose; Docker's
restart policy must stay `no`, avoiding an out-of-order daemon restart.

Uninstall stops gateway before disconnecting WP, then removes only Compose-owned
objects. Never flush host rules, restore MariaDB, edit Intelligence guards or
touch scheduler. WP integration rollback is separate and must restore its exact
previous bytes before declaring full uninstall. Safe rollback loses Dropify
availability but preserves isolation.

Health is fail-closed DNS/IP-set freshness; daemon exit stops the service.
Controller logs only status/count/TTL; Squid access/cache logs are disabled.
Docker logs rotate. TLS denials/latency metrics still need integration: do not
claim full observability from the current healthcheck.

## Remaining deployment gates

* WP HTTP adapter reviewed with A4, paths/methods and capabilities; no order/import.
* Full gateway topology tests: auth, DNS filtering, TTL failure/recovery, Docker
  and host cold boot, install/uninstall twice, rollback, protected routes.
* Automated secret issuance/permissions, systemd installation and complete receipt.
* Full CI success of exact SHA and independent A1 review.
* Operator explicitly authorized PROD, but this does not waive technical gates.
  Coming soon, TEST and Intelligence remain unchanged. Mercado Pago is an exact
  CONNECT destination for reviewed reads only; its payment gateway stays
  inactive, as does Action Scheduler.

## SMTPS relay (`mail.spacemail.com:465`)

The gateway also runs a raw TCP relay (`gateway.py --mail-relay`, uid `nobody`)
that listens on `172.30.246.2:465`, serves only `172.30.246.3` and forwards to
`mail.spacemail.com:465`. It does not terminate TLS and cannot read mail: the
client verifies the certificate. The name is a third expiring nft set
(`spacemail`) fed by the same DNS controller, and only the relay uid may reach
that set, only on 465. Output stays default-deny. The relay is not part of the
health aggregate (like Mercado Pago, it must not block Dropi), but if the relay
process dies the gateway stops, as it does for any child.

Core (`src/Commerce/MailRelay.php`, `phpmailer_init` at `PHP_INT_MAX`) acts only
when `BAKATA_COMMERCE_PROXY_CONFIG` is defined and the mailer is SMTP,
`mail.spacemail.com`, port 465, `ssl`: it connects to `bakata-commerce-proxy`
and forces `verify_peer`, `verify_peer_name` and `peer_name=mail.spacemail.com`.

Proof: `BAKATA_MAIL_RELAY_DOCKER=1 BAKATA_MAIL_RELAY_IMAGE=<image>
python scripts/test_bci_mail_relay.py` (disposable topology, local TLS stand-in,
self-generated certificates, no real mail).

## Anonymous buyer routes (Mercado Pago Checkout Pro)

`CatalogProxy::request()` requires `manage_woocommerce`, except for the routes in
`CatalogProxy::buyerFlowAllowed()`, which an anonymous visitor (the buyer paying,
or Mercado Pago's payment notification) may use on `api.mercadopago.com`:

* `POST /v1/asgard/preferences` (create the preference);
* `GET /v1/payments/{id}` and `GET /merchant_orders/{id}` (notification lookup);
* `GET /v1/asgard/payment-methods` and `GET /sites/{SITE}/payment_methods`
  (read-only lists loaded with pages).

Everything else keeps the capability: `/checkout/preferences`, credentials,
`/users/me`, `/applications/{id}`, `merchant_orders/search`, every Dropi route.
`/ppcore/...` (payment-method list, telemetry) and `/v1/asgard/notification/...`
are not in `allowed()` and stay denied for everyone. Exact path and method, no
query, TLS verification, header allowlist, 64 KiB request / 512 KiB response caps
and the 5 s connect / 20 s total timeouts apply to buyers unchanged. A transport
failure or timeout returns a `WP_Error`; the gateway turns it into a declined
payment (HTTP 400, order stays `pending`), not a fatal. Contract:
`python scripts/test_bci_commerce_buyer.py`.

Activation is unchanged: the filter registers only when `wp-config.php` defines
`BAKATA_COMMERCE_PROXY_CONFIG` (`/run/bakata-commerce-client/config.json`; applied
by `infra/prod4gb/enable-catalog-proxy.sh`). Without it, WordPress goes direct
and the buyer exemption does not exist.

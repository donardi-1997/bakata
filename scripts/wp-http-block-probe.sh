#!/usr/bin/env bash
# Real WordPress regression for WP_Http::block_request().
# Runs inside the disposable sandbox CLI container through dev_e2e (wp-script).
# Proves that WP_ACCESSIBLE_HOSTS is the only mechanism that exempts a host
# from WP_HTTP_BLOCK_EXTERNAL, and that Dropify + Mercado Pago must both be in
# the centralized allowlist.
set -euo pipefail

if [[ "${BAKATA_CI_FIXTURES:-}" != 1 ]]; then
  echo 'BAKATA_CI_FIXTURES=1 is required' >&2
  exit 2
fi
host="$(wp option get home | sed -E 's#^https?://([^/:]+).*#\1#')"
if [[ "$host" != localhost && "$host" != 127.0.0.1 ]]; then
  echo "refusing to run outside a localhost sandbox: $host" >&2
  exit 2
fi

probe() {
  local label="$1" allowlist="$2" dropi_blocked="$3" mp_blocked="$4"
  local constants
  constants="$(mktemp /tmp/bab-http-constants.XXXXXX)"
  cat > "$constants" <<PHP
<?php
define('WP_HTTP_BLOCK_EXTERNAL', true);
define('WP_ACCESSIBLE_HOSTS', '${allowlist}');
PHP
  echo "== ${label}: WP_ACCESSIBLE_HOSTS='${allowlist}' =="
  DROPI_BLOCKED="$dropi_blocked" MP_BLOCKED="$mp_blocked" \
    wp --require="$constants" eval '
$http = new WP_Http();
$cases = [
    ["https://api.dropi.co/integrations/categories/", getenv("DROPI_BLOCKED") === "1"],
    ["https://api.dropi.co/integrations/products/index", getenv("DROPI_BLOCKED") === "1"],
    ["https://api.mercadopago.com/v1/payments", getenv("MP_BLOCKED") === "1"],
    ["https://example.invalid/integrations/x", true],
];
foreach ($cases as [$url, $expected]) {
    $actual = $http->block_request($url);
    printf("%-58s blocked=%-5s expected=%-5s\n", $url,
        var_export($actual, true), var_export($expected, true));
    if ($actual !== $expected) {
        throw new RuntimeException("block_request mismatch: " . $url);
    }
}
'
  rm -f "$constants"
}

probe "Dropi missing from an existing allowlist (reproduces PROD)" "api.mercadopago.com" 1 0
probe "centralized commercial allowlist" "api.dropi.co,api.mercadopago.com" 0 0
probe "Dropi-only allowlist blocks Mercado Pago" "api.dropi.co" 0 1
echo "WP_HTTP_BLOCK_PROBE_OK"

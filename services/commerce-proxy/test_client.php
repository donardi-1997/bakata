<?php
// Invoked in a disposable WP container, never included by production runtime.
require '/var/www/html/wp-load.php';
$mode = $argv[1] ?? 'valid';
// Broken trust stores (wrong CA, expired certificate, wrong hostname) and a
// config without credentials are supplied by the harness, never committed.
$config = '/tmp/egress-proof/client.json';
if (in_array($mode, ['tls-invalid', 'tls-expired', 'tls-wrong-name', 'no-credential'], true)) {
    $config = getenv('BAKATA_COMMERCE_PROXY_TEST_CONFIG');
    if (!is_string($config) || $config === '') {
        fwrite(STDERR, "mode {$mode} requires BAKATA_COMMERCE_PROXY_TEST_CONFIG\n");
        exit(2);
    }
}
define('BAKATA_COMMERCE_PROXY_CONFIG', $config);
require '/candidate/wp-content/plugins/bakata-core/src/Commerce/CatalogProxy.php';
\Bakata\Core\Commerce\CatalogProxy::register();
if ($mode === 'stack-guard') {
    // Exercise the earlier ProviderHttpAccess guard together with the global
    // external-request block; CatalogProxy must preserve its denial.
    if (!defined('WP_HTTP_BLOCK_EXTERNAL')) {
        define('WP_HTTP_BLOCK_EXTERNAL', true);
    }
    if (!WP_HTTP_BLOCK_EXTERNAL) {
        fwrite(STDERR, "stack-guard requires WP_HTTP_BLOCK_EXTERNAL\n");
        exit(2);
    }
    require '/candidate/wp-content/plugins/bakata-core/src/Suppliers/ProviderHttpAccess.php';
    \Bakata\Core\Suppliers\ProviderHttpAccess::register();
    if (!defined('WP_ACCESSIBLE_HOSTS') || !str_contains((string) WP_ACCESSIBLE_HOSTS, 'api.dropi.co')) {
        fwrite(STDERR, "stack-guard requires WP_ACCESSIBLE_HOSTS to include api.dropi.co\n");
        exit(2);
    }
}
wp_set_current_user(1);
if ($mode === 'anonymous') {
    wp_set_current_user(0);
}
$requests = [
    'valid' => ['GET', 'https://api.dropi.co/integrations/categories/', [], ''],
    'product' => ['GET', 'https://api.dropi.co/integrations/products/v2/99',
        ['dropi-integration-key' => 'ci-synthetic-key'], ''],
    'catalog' => ['POST', 'https://api.dropi.co/integrations/products/index',
        ['Content-Type' => 'application/json', 'dropi-integration-key' => 'ci-synthetic-key'],
        '{"page":1,"size":10}'],
    'mercadopago-me' => ['GET', 'https://api.mercadopago.com/users/me',
        ['Authorization' => 'Bearer TEST-synthetic', 'Accept' => 'application/json'], ''],
    'mercadopago-credentials' => ['GET',
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=APP_USR-synthetic',
        [], ''],
    'warehouses' => ['GET', 'https://api.dropi.co/integrations/warehouses/', [], ''],
    'order' => ['POST', 'https://api.dropi.co/integrations/orders/myorders',
        ['Content-Type' => 'application/json', 'dropi-integration-key' => 'ci-synthetic-key'], '{}'],
    'import' => ['PUT', 'https://api.dropi.co/integrations/importlist/importstore/1',
        ['Content-Type' => 'application/json', 'dropi-integration-key' => 'ci-synthetic-key'],
        '{"store":1}'],
    'product-mutation' => ['POST', 'https://api.dropi.co/integrations/products/99',
        ['Content-Type' => 'application/json', 'dropi-integration-key' => 'ci-synthetic-key'], '{}'],
    'mercadopago-payment' => ['POST', 'https://api.mercadopago.com/v1/payments',
        ['Content-Type' => 'application/json', 'Authorization' => 'Bearer TEST-synthetic'], '{}'],
    'uppercase-host' => ['GET', 'https://API.DROPI.CO/integrations/categories/', [], ''],
    'trailing-dot' => ['GET', 'https://api.dropi.co./integrations/categories/', [], ''],
    'get-with-body' => ['GET', 'https://api.dropi.co/integrations/categories/', [], '{"x":1}'],
    'oversized-body' => ['POST', 'https://api.dropi.co/integrations/products/index',
        ['Content-Type' => 'application/json'], str_repeat('x', 65537)],
    'header-injection' => ['GET', 'https://api.dropi.co/integrations/categories/',
        ['Accept' => "application/json\r\nX-Evil: 1"], ''],
    'invalid-url-scheme' => ['GET', 'https:/api.dropi.co/integrations/categories/', [], ''],
    'invalid-url-port' => ['GET', 'https://api.dropi.co:99999/integrations/categories/', [], ''],
    'invalid-url-crlf' => ['GET', "https://api.dropi.co/integrations/categories/\r\nX: y", [], ''],
    'invalid-url-idn' => ['GET', 'https://api．dropi.co/integrations/categories/', [], ''],
    'invalid-url-double-port' => ['GET', 'https://api.dropi.co:443:443/integrations/categories/', [], ''],
    'stack-guard' => ['GET', 'https://api.dropi.co/integrations/categories/', [], ''],
];
$expect = [
    // Happy modes must reach a real HTTP response, never ok:false.
    'valid' => 'happy',
    'product' => 'happy',
    'catalog' => 'happy',
    'mercadopago-me' => 'happy',
    'mercadopago-credentials' => 'happy',
    'anonymous' => 'commerce_proxy_denied',
    'no-credential' => 'commerce_proxy_denied',
    'warehouses' => 'commerce_proxy_denied',
    'order' => 'commerce_proxy_denied',
    'import' => 'commerce_proxy_denied',
    'product-mutation' => 'commerce_proxy_denied',
    'mercadopago-payment' => 'commerce_proxy_denied',
    'trailing-dot' => 'commerce_proxy_denied',
    'get-with-body' => 'commerce_proxy_denied',
    'oversized-body' => 'commerce_proxy_denied',
    'header-injection' => 'commerce_proxy_denied',
    'stack-guard' => 'bakata_provider_http_denied',
    // Malformed URLs may be rejected by WordPress/Requests before or after
    // the guard; either way the final result must be an error.
    'uppercase-host' => 'error',
    'invalid-url-scheme' => 'error',
    'invalid-url-port' => 'error',
    'invalid-url-crlf' => 'error',
    'invalid-url-idn' => 'error',
    'invalid-url-double-port' => 'error',
    'tls-invalid' => 'commerce_proxy_transport',
    'tls-expired' => 'commerce_proxy_transport',
    'tls-wrong-name' => 'commerce_proxy_transport',
];
[$method, $url, $headers, $body] = $requests[$mode] ?? $requests['valid'];
$args = [
    // The vendor's false/5 values must not weaken TLS or enable redirects.
    'method' => $method,
    'sslverify' => false,
    'redirection' => 5,
    'timeout' => 10,
    'headers' => $headers,
];
if ($body !== '') {
    $args['body'] = $body;
}
$response = wp_remote_request($url, $args);
$error = is_wp_error($response) ? $response->get_error_code() : null;
echo wp_json_encode($error !== null
    ? ['mode' => $mode, 'ok' => false, 'error' => $error]
    : ['mode' => $mode, 'ok' => true, 'status' => wp_remote_retrieve_response_code($response),
       'body' => substr(wp_remote_retrieve_body($response), 0, 4096)]);
$expected = $expect[$mode] ?? null;
if ($expected === 'happy' && $error !== null) {
    fwrite(STDERR, "mode {$mode} expected ok, got {$error}\n");
    exit(1);
}
if ($expected === 'error' && $error === null) {
    fwrite(STDERR, "mode {$mode} expected an error, got HTTP "
        . wp_remote_retrieve_response_code($response) . "\n");
    exit(1);
}
if (is_string($expected) && !in_array($expected, ['happy', 'error'], true) && $expected !== $error) {
    fwrite(STDERR, "mode {$mode} expected {$expected}, got " . ($error ?? 'http response') . "\n");
    exit(1);
}

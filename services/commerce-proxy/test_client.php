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
    'warehouses' => ['GET', 'https://api.dropi.co/integrations/warehouses/', [], ''],
    'order' => ['POST', 'https://api.dropi.co/integrations/orders/myorders',
        ['Content-Type' => 'application/json', 'dropi-integration-key' => 'ci-synthetic-key'], '{}'],
    'import' => ['PUT', 'https://api.dropi.co/integrations/importlist/importstore/1',
        ['Content-Type' => 'application/json', 'dropi-integration-key' => 'ci-synthetic-key'],
        '{"store":1}'],
    'product-mutation' => ['POST', 'https://api.dropi.co/integrations/products/99',
        ['Content-Type' => 'application/json', 'dropi-integration-key' => 'ci-synthetic-key'], '{}'],
    'mercadopago-me' => ['GET', 'https://api.mercadopago.com/users/me',
        ['Authorization' => 'Bearer TEST-synthetic', 'Accept' => 'application/json'], ''],
    'mercadopago-credentials' => ['GET',
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=APP_USR-synthetic',
        [], ''],
    'mercadopago-payment' => ['POST', 'https://api.mercadopago.com/v1/payments',
        ['Content-Type' => 'application/json', 'Authorization' => 'Bearer TEST-synthetic'], '{}'],
];
$expect = [
    'anonymous' => 'commerce_proxy_denied',
    'no-credential' => 'commerce_proxy_denied',
    'warehouses' => 'commerce_proxy_denied',
    'order' => 'commerce_proxy_denied',
    'import' => 'commerce_proxy_denied',
    'product-mutation' => 'commerce_proxy_denied',
    'mercadopago-payment' => 'commerce_proxy_denied',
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
if (isset($expect[$mode]) && $expect[$mode] !== $error) {
    fwrite(STDERR, "mode {$mode} expected {$expect[$mode]}, got " . ($error ?? 'http response') . "\n");
    exit(1);
}

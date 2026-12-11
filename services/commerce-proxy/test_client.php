<?php
// Invoked in a disposable WP container, never included by production runtime.
require '/var/www/html/wp-load.php';
define('BAKATA_COMMERCE_PROXY_CONFIG', '/tmp/egress-proof/client.json');
require '/candidate/wp-content/plugins/bakata-core/src/Commerce/CatalogProxy.php';
\Bakata\Core\Commerce\CatalogProxy::register();
wp_set_current_user(1);
$mode = $argv[1] ?? 'valid';
if ($mode === 'anonymous') {
    wp_set_current_user(0);
}
$url = $mode === 'order'
    ? 'https://api.dropi.co/integrations/orders'
    : 'https://api.dropi.co/integrations/categories/';
$response = wp_remote_get($url, ['sslverify' => false, 'redirection' => 5]);
echo wp_json_encode(is_wp_error($response)
    ? ['ok' => false, 'error' => $response->get_error_code()]
    : ['ok' => true, 'status' => wp_remote_retrieve_response_code($response),
       'body' => wp_remote_retrieve_body($response)]);

<?php
/**
 * Plugin Name: Bakatá Lightsail QA Guard
 */
defined('ABSPATH') || exit;
add_filter('pre_http_request', static function () {
    return new WP_Error('qa_offline', 'Outbound HTTP is disabled in QA');
}, PHP_INT_MAX);
add_filter('pre_wp_mail', '__return_false', PHP_INT_MAX);
add_filter('woocommerce_available_payment_gateways', static function () { return []; }, PHP_INT_MAX);
add_action('woocommerce_after_checkout_validation', static function ($data, $errors) {
    $errors->add('qa_no_checkout', 'Order submission disabled in QA until sandbox approval.');
}, PHP_INT_MAX, 2);
add_filter('rest_pre_dispatch', static function ($result, $server, $request) {
    // Only session-local cart quantity and removal writes. WooCommerce still
    // enforces its own nonce/Cart-Token, cart ownership and quantity checks.
    // Never exempt a namespace, batch route, checkout, or admin endpoint.
    $method = $request->get_method();
    $route = $request->get_route();
    if (in_array($method, ['GET', 'HEAD', 'OPTIONS'], true)) {
        return $result;
    }
    if (wp_get_environment_type() === 'staging' && $method === 'POST'
        && in_array($route, ['/wc/store/v1/cart/update-item', '/wc/store/v1/cart/remove-item'], true)) {
        return $result;
    }
    return new WP_Error('qa_rest_write_disabled', 'REST writes disabled in QA', ['status' => 403]);
}, PHP_INT_MAX, 3);
add_filter('pre_option_blog_public', static function () { return '0'; }, PHP_INT_MAX);
add_action('wp_body_open', static function () {
    echo '<div role="status" style="background:#7f1d1d;color:#fff;padding:12px;text-align:center">QA — datos sintéticos, sin pagos ni pedidos reales.</div>';
}, 1);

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
    // Candidate for PR #150 review only: admit exactly one cart mutation
    // through Store API batch. Never allow batch generically. WooCommerce's
    // own batch callback still validates nonce, Cart-Token and session.
    if (wp_get_environment_type() === 'staging' && $method === 'POST'
        && $route === '/wc/store/v1/batch' && is_object($request)
        && method_exists($request, 'get_json_params')) {
        $payload = $request->get_json_params();
        if (is_array($payload)
            && !array_diff(array_keys($payload), ['requests', 'validation'])
            && (!isset($payload['validation']) || $payload['validation'] === 'normal')
            && isset($payload['requests']) && is_array($payload['requests'])
            && count($payload['requests']) === 1) {
            $op = $payload['requests'][0] ?? null;
            if (is_array($op)
                && !array_diff(array_keys($op), ['method', 'path', 'body', 'headers'])
                && ($op['method'] ?? null) === 'POST'
                && in_array($op['path'] ?? null, [
                    '/wc/store/v1/cart/update-item',
                    '/wc/store/v1/cart/remove-item',
                ], true)) {
                $headers = $op['headers'] ?? [];
                $header_names = is_array($headers) ? array_map('strtolower', array_keys($headers)) : ['invalid'];
                $nonce_header_ok = empty($headers)
                    || (count($headers) === 1
                        && isset($headers['Nonce']) && is_string($headers['Nonce']))
                    || (count($headers) === 1
                        && isset($headers['nonce']) && is_string($headers['nonce']));
                $body = $op['body'] ?? null;
                $is_remove = $op['path'] === '/wc/store/v1/cart/remove-item';
                $expected_body_keys = $is_remove ? ['key'] : ['key', 'quantity'];
                $body_keys = is_array($body) ? array_keys($body) : [];
                $cart = function_exists('WC') ? WC()->cart : null;
                $items = $cart ? $cart->get_cart() : [];
                $synthetic_key = is_array($body) && isset($body['key']) && is_string($body['key'])
                    && isset($items[$body['key']])
                    && in_array((int) ($items[$body['key']]['product_id'] ?? 0), [10, 11, 12], true);
                $quantity_ok = $is_remove
                    || (isset($body['quantity']) && is_int($body['quantity'])
                        && $body['quantity'] >= 1 && $body['quantity'] <= 3);
                if ($synthetic_key
                    && count($body_keys) === count($expected_body_keys)
                    && !array_diff($body_keys, $expected_body_keys)
                    && !array_diff($expected_body_keys, $body_keys)
                    && $nonce_header_ok && (empty($header_names) || $header_names === ['nonce'])
                    && $quantity_ok) {
                    return $result;
                }
            }
        }
    }
    return new WP_Error('qa_rest_write_disabled', 'REST writes disabled in QA', ['status' => 403]);
}, PHP_INT_MAX, 3);
add_filter('pre_option_blog_public', static function () { return '0'; }, PHP_INT_MAX);
add_action('wp_body_open', static function () {
    echo '<div role="status" style="background:#7f1d1d;color:#fff;padding:12px;text-align:center">QA — datos sintéticos, sin pagos ni pedidos reales.</div>';
}, 1);

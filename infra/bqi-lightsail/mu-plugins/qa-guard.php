<?php
/**
 * Plugin Name: Bakatá Lightsail QA Guard
 */
defined('ABSPATH') || exit;
function bqi_qa_json_has_duplicate_object_keys($json) {
    if (!is_string($json)) {
        return true;
    }
    $length = strlen($json);
    $objects = [];
    for ($i = 0; $i < $length; $i++) {
        if ($json[$i] === '{') {
            $objects[] = [];
            continue;
        }
        if ($json[$i] === '}') {
            if ($objects) {
                array_pop($objects);
            }
            continue;
        }
        if ($json[$i] !== '"') {
            continue;
        }
        $start = $i++;
        while ($i < $length) {
            if ($json[$i] === '\\') {
                $i += 2;
                continue;
            }
            if ($json[$i] === '"') {
                break;
            }
            $i++;
        }
        if ($i >= $length) {
            return true;
        }
        $token = substr($json, $start, $i - $start + 1);
        $next = $i + 1;
        while ($next < $length && ctype_space($json[$next])) {
            $next++;
        }
        if (($json[$next] ?? null) !== ':') {
            continue;
        }
        if (!$objects) {
            return true;
        }
        try {
            $key = json_decode($token, true, 512, JSON_THROW_ON_ERROR);
        } catch (Throwable $error) {
            return true;
        }
        if (!is_string($key)) {
            return true;
        }
        $last = count($objects) - 1;
        if (array_key_exists($key, $objects[$last])) {
            return true;
        }
        $objects[$last][$key] = true;
    }
    return false;
}
/**
 * Validate a synthetic cart batch candidate without initializing WooCommerce
 * state. The caller must explicitly enable the candidate; the REST guard below
 * deliberately does not invoke this validator pending review/approval.
 */
function bqi_qa_is_allowed_cart_batch($request, $enabled = false, $cart = null) {
    if ($enabled !== true || !is_object($request)
        || !method_exists($request, 'get_json_params')
        || !method_exists($request, 'get_body')
        || !method_exists($request, 'get_content_type')
        || !method_exists($request, 'get_params')
        || !method_exists($request, 'get_query_params')
        || !method_exists($request, 'get_body_params')
        || !method_exists($request, 'get_url_params')) {
        return false;
    }
    $content_type = $request->get_content_type();
    if (!is_array($content_type) || ($content_type['value'] ?? null) !== 'application/json'
        || $request->get_query_params() !== []
        || $request->get_body_params() !== []
        || $request->get_url_params() !== []) {
        return false;
    }
    if (bqi_qa_json_has_duplicate_object_keys($request->get_body())) {
        return false;
    }
    try {
        $decoded = json_decode($request->get_body(), true, 512, JSON_THROW_ON_ERROR);
    } catch (Throwable $error) {
        return false;
    }
    $payload = $request->get_json_params();
    $effective = $request->get_params();
    if (!is_array($decoded) || !is_array($payload) || $payload !== $decoded
        || !is_array($effective) || $effective !== $payload
        || array_diff(array_keys($payload), ['requests', 'validation'])
        || (array_key_exists('validation', $payload) && $payload['validation'] !== 'normal')
        || !isset($payload['requests']) || !is_array($payload['requests'])
        || array_keys($payload['requests']) !== [0]) {
        return false;
    }
    $operation = $payload['requests'][0];
    if (!is_array($operation)
        || array_diff(array_keys($operation), ['method', 'path', 'body', 'headers'])
        || ($operation['method'] ?? null) !== 'POST'
        || !in_array($operation['path'] ?? null, [
            '/wc/store/v1/cart/update-item',
            '/wc/store/v1/cart/remove-item',
        ], true)
        || !array_key_exists('body', $operation) || !is_array($operation['body'])) {
        return false;
    }
    $headers = array_key_exists('headers', $operation) ? $operation['headers'] : [];
    if (!is_array($headers) || count($headers) > 1) {
        return false;
    }
    foreach ($headers as $name => $value) {
        if (strtolower((string) $name) !== 'nonce' || !is_string($value) || $value === '') {
            return false;
        }
    }
    $is_remove = $operation['path'] === '/wc/store/v1/cart/remove-item';
    $expected_keys = $is_remove ? ['key'] : ['key', 'quantity'];
    $body = $operation['body'];
    $body_keys = array_keys($body);
    sort($expected_keys);
    sort($body_keys);
    if ($body_keys !== $expected_keys || !isset($body['key']) || !is_string($body['key'])
        || $body['key'] === '' || !is_object($cart) || !is_a($cart, 'WC_Cart')
        || !method_exists($cart, 'get_cart_contents')) {
        return false;
    }
    if (!$is_remove && (!isset($body['quantity']) || !is_int($body['quantity'])
        || $body['quantity'] < 1 || $body['quantity'] > 3)) {
        return false;
    }
    // Do not call get_cart()/wc_load_cart() here: Store API's own cart loader
    // runs later in the route callback, after rest_pre_dispatch.
    $items = $cart->get_cart_contents();
    if (!is_array($items) || !isset($items[$body['key']]) || !is_array($items[$body['key']])) {
        return false;
    }
    $product_id = $items[$body['key']]['product_id'] ?? null;
    return is_int($product_id) && in_array($product_id, [10, 11, 12], true);
}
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
    // Batch stays denied in this guard. The validator above is a testable
    // candidate only; Store API cart state is initialized in the endpoint
    // callback, after this filter executes.
    return new WP_Error('qa_rest_write_disabled', 'REST writes disabled in QA', ['status' => 403]);
}, PHP_INT_MAX, 3);
add_filter('pre_option_blog_public', static function () { return '0'; }, PHP_INT_MAX);
add_action('wp_body_open', static function () {
    echo '<div role="status" style="background:#7f1d1d;color:#fff;padding:12px;text-align:center">QA — datos sintéticos, sin pagos ni pedidos reales.</div>';
}, 1);

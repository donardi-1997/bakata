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
function bqi_qa_batch_candidate_enabled() {
    return defined('BQI_QA_ENABLE_CART_REMOVE_BATCH')
        && BQI_QA_ENABLE_CART_REMOVE_BATCH === true
        && wp_get_environment_type() === 'staging';
}
/**
 * Permit no query string or exactly one literal _locale=site parameter.
 * Inspect both WP's parsed values and the raw query to reject duplicate keys
 * that parse_str/WP_REST_Request could otherwise collapse.
 */
function bqi_qa_batch_locale_query_is_allowed($request) {
    if (!is_object($request)
        || !method_exists($request, 'get_query_params')) {
        return false;
    }
    $query_params = $request->get_query_params();
    $server_params = method_exists($request, 'get_server_params')
        ? $request->get_server_params()
        : $_SERVER;
    if (!is_array($server_params)) {
        return false;
    }
    $raw_query = $server_params['QUERY_STRING'] ?? '';
    if (!is_string($raw_query) || !is_array($query_params)) {
        return false;
    }
    if ($raw_query === '') {
        return $query_params === [];
    }
    return $raw_query === '_locale=site'
        && $query_params === ['_locale' => 'site'];
}
/**
 * Validate the exact sanitized batch structure observed from Checkout Blocks.
 * Returns the single operation or false, without touching WooCommerce state.
 */
function bqi_qa_cart_remove_batch_operation($request) {
    if (!is_object($request)
        || !method_exists($request, 'get_method')
        || !method_exists($request, 'get_route')
        || !method_exists($request, 'get_json_params')
        || !method_exists($request, 'get_body')
        || !method_exists($request, 'get_content_type')
        || !method_exists($request, 'get_params')
        || !method_exists($request, 'get_query_params')
        || !method_exists($request, 'get_body_params')
        || !method_exists($request, 'get_url_params')
        || $request->get_method() !== 'POST'
        || $request->get_route() !== '/wc/store/v1/batch') {
        return false;
    }
    $content_type = $request->get_content_type();
    if (!is_array($content_type) || ($content_type['value'] ?? null) !== 'application/json'
        || !bqi_qa_batch_locale_query_is_allowed($request)
        || $request->get_body_params() !== []
        || $request->get_url_params() !== []
        || bqi_qa_json_has_duplicate_object_keys($request->get_body())) {
        return false;
    }
    try {
        $decoded = json_decode($request->get_body(), true, 512, JSON_THROW_ON_ERROR);
    } catch (Throwable $error) {
        return false;
    }
    $payload = $request->get_json_params();
    $effective = $request->get_params();
    $expected_effective = is_array($payload) ? $payload : [];
    if (($request->get_query_params()['_locale'] ?? null) === 'site') {
        $expected_effective['_locale'] = 'site';
    }
    if (!is_array($decoded) || array_keys($decoded) !== ['requests']
        || !is_array($payload) || $payload !== $decoded
        || !is_array($effective)
        || array_diff(array_keys($effective), ['requests', '_locale', 'validation'])
        || ($effective['requests'] ?? null) !== $payload['requests']
        || (array_key_exists('_locale', $effective) && $effective['_locale'] !== 'site')
        || (array_key_exists('_locale', $expected_effective) !== array_key_exists('_locale', $effective))
        || (array_key_exists('validation', $effective) && $effective['validation'] !== 'normal')
        || !isset($payload['requests']) || !is_array($payload['requests'])
        || array_keys($payload['requests']) !== [0]) {
        return false;
    }
    $operation = $payload['requests'][0];
    if (!is_array($operation)
        || array_diff(array_keys($operation), ['method', 'path', 'data', 'cache', 'body', 'headers'])
        || ($operation['method'] ?? null) !== 'POST'
        || ($operation['path'] ?? null) !== '/wc/store/v1/cart/remove-item'
        || !isset($operation['data']) || !is_array($operation['data'])
        || !isset($operation['body']) || !is_array($operation['body'])
        || !isset($operation['headers']) || !is_array($operation['headers'])
        || (array_key_exists('cache', $operation)
            && (!is_string($operation['cache']) || $operation['cache'] !== 'no-store'))) {
        return false;
    }
    if (count($operation['headers']) !== 1) {
        return false;
    }
    $header_name = array_key_first($operation['headers']);
    $nonce = $operation['headers'][$header_name];
    if (strtolower((string) $header_name) !== 'nonce' || !is_string($nonce) || $nonce === '') {
        return false;
    }
    $body = $operation['body'];
    $data = $operation['data'];
    if (array_keys($body) !== ['key'] || array_keys($data) !== ['key']
        || !isset($body['key'], $data['key'])
        || !is_string($body['key']) || !is_string($data['key']) || $body['key'] === ''
        || $data['key'] !== $body['key']) {
        return false;
    }
    // Canonicalize only the internal preflight view; the WP request remains
    // untouched so WooCommerce's native header handling/authentication runs.
    $operation['headers'] = ['nonce' => $nonce];
    return $operation;
}
/**
 * Validate nonce, active WooCommerce session, and item ownership after the
 * REST callback lifecycle initialized the cart. The Store API repeats its
 * native nonce check in the inner remove endpoint.
 */
function bqi_qa_is_allowed_cart_batch($request, $enabled = false, $cart = null, $session = null) {
    if ($enabled !== true || !bqi_qa_batch_candidate_enabled()
        || !function_exists('wp_verify_nonce')) {
        return false;
    }
    $operation = bqi_qa_cart_remove_batch_operation($request);
    if (!is_array($operation)
        || !wp_verify_nonce($operation['headers']['nonce'], 'wc_store_api')
        || !is_object($session) || !method_exists($session, 'has_session')
        || !$session->has_session() || !method_exists($session, 'get_customer_id')
        || !is_string($session->get_customer_id()) || $session->get_customer_id() === ''
        || !is_object($cart) || !is_a($cart, 'WC_Cart')
        || !method_exists($cart, 'get_cart_contents')) {
        return false;
    }
    $items = $cart->get_cart_contents();
    $key = $operation['body']['key'];
    if (!is_array($items) || !isset($items[$key]) || !is_array($items[$key])) {
        return false;
    }
    $product_id = $items[$key]['product_id'] ?? null;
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
    // Disabled by default. With explicit approval, let only the observed shape
    // reach rest_request_before_callbacks for session/cart validation.
    if (bqi_qa_batch_candidate_enabled() && $method === 'POST'
        && $route === '/wc/store/v1/batch'
        && is_array(bqi_qa_cart_remove_batch_operation($request))) {
        return $result;
    }
    return new WP_Error('qa_rest_write_disabled', 'REST writes disabled in QA', ['status' => 403]);
}, PHP_INT_MAX, 3);
add_filter('rest_request_before_callbacks', static function ($response, $handler, $request) {
    if (!bqi_qa_batch_candidate_enabled()
        || !is_object($request)
        || $request->get_method() !== 'POST'
        || $request->get_route() !== '/wc/store/v1/batch') {
        return $response;
    }
    if (is_wp_error($response)) {
        return $response;
    }
    $operation = bqi_qa_cart_remove_batch_operation($request);
    if (!is_array($operation)
        || !function_exists('wp_verify_nonce')
        || !wp_verify_nonce($operation['headers']['nonce'], 'wc_store_api')) {
        return new WP_Error('qa_rest_write_disabled', 'Invalid QA batch candidate', ['status' => 403]);
    }
    try {
        // WC Store API normally loads the cart in the route callback, which is
        // after rest_pre_dispatch. Initialize at this pre-callback boundary.
        if (!did_action('woocommerce_load_cart_from_session')) {
            wc_load_cart();
        }
    } catch (Throwable $error) {
        return new WP_Error('qa_rest_write_disabled', 'Unable to initialize QA cart session', ['status' => 403]);
    }
    $woo = function_exists('WC') ? WC() : null;
    $cart = is_object($woo) ? ($woo->cart ?? null) : null;
    if (!($cart instanceof WC_Cart) || !method_exists($cart, 'get_cart')) {
        return new WP_Error('qa_rest_write_disabled', 'QA cart initialization failed', ['status' => 403]);
    }
    // Match Store API CartController::load_cart(): loading the session with
    // wc_load_cart() alone does not guarantee cart contents are hydrated.
    $cart->cart_context = 'store-api';
    try {
        $cart->get_cart();
    } catch (Throwable $error) {
        return new WP_Error('qa_rest_write_disabled', 'Unable to hydrate QA cart', ['status' => 403]);
    }
    if (!is_object($woo)
        || !bqi_qa_is_allowed_cart_batch($request, true, $cart, $woo->session ?? null)) {
        return new WP_Error('qa_rest_write_disabled', 'QA batch cart/session validation failed', ['status' => 403]);
    }
    return $response;
}, PHP_INT_MAX, 3);
add_filter('pre_option_blog_public', static function () { return '0'; }, PHP_INT_MAX);
add_action('wp_body_open', static function () {
    echo '<div role="status" style="background:#7f1d1d;color:#fff;padding:12px;text-align:center">QA — datos sintéticos, sin pagos ni pedidos reales.</div>';
}, 1);

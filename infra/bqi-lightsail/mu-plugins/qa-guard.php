<?php
/**
 * Plugin Name: Bakatá Lightsail QA Guard
 */
defined('ABSPATH') || exit;

function bqi_qa_mp_sandbox_enabled() {
    if (getenv('BQI_QA_MP_SANDBOX_APPROVED') !== '1'
        || wp_get_environment_type() !== 'staging'
        || get_option('siteurl') !== 'https://qa.bakata.store'
        || !in_array(get_option('_test_user_v1', false), [1, '1', true], true)
        || (string) get_option('_mp_client_id', '') !== '6096362535288103') {
        return false;
    }

    $test_mode = get_option('checkbox_checkout_test_mode', 'yes') === 'yes';
    $token = get_option(
        $test_mode ? '_mp_access_token_test' : '_mp_access_token_prod',
        ''
    );

    return is_string($token) && $token !== '';
}

function bqi_qa_synthetic_cart_is_valid($cart) {
    if (!is_object($cart)
        || !is_a($cart, 'WC_Cart')
        || !method_exists($cart, 'get_cart')) {
        return false;
    }

    $items = $cart->get_cart();
    if (!is_array($items) || !$items) {
        return false;
    }

    foreach ($items as $item) {
        $product = is_array($item) ? ($item['data'] ?? null) : null;
        $quantity = is_array($item) ? ($item['quantity'] ?? null) : null;
        if (!is_object($product)
            || !method_exists($product, 'get_sku')
            || !in_array($product->get_sku(), [
                'QA-SYN-001', 'QA-SYN-002', 'QA-SYN-003',
            ], true)
            || !is_numeric($quantity)
            || (float) $quantity <= 0) {
            return false;
        }
    }

    return true;
}

function bqi_qa_sandbox_checkout_is_allowed($data) {
    if (!bqi_qa_mp_sandbox_enabled()
        || !is_array($data)
        || ($data['payment_method'] ?? null) !== 'woo-mercado-pago-basic'
        || !function_exists('get_woocommerce_currency')
        || get_woocommerce_currency() !== 'COP'
        || !function_exists('WC')) {
        return false;
    }

    $woo = WC();
    return is_object($woo)
        && bqi_qa_synthetic_cart_is_valid($woo->cart ?? null);
}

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
 * Allow no query string or one literal Store API locale parameter only.
 */
function bqi_qa_batch_locale_query_is_allowed($request) {
    if (!is_object($request) || !method_exists($request, 'get_query_params')) {
        return false;
    }

    $query_params = $request->get_query_params();
    $server_params = method_exists($request, 'get_server_params')
        ? $request->get_server_params()
        : $_SERVER;

    if (!is_array($server_params) || !is_array($query_params)) {
        return false;
    }

    $raw_query = $server_params['QUERY_STRING'] ?? '';
    if (!is_string($raw_query)) {
        return false;
    }
    if ($raw_query === '') {
        return $query_params === [];
    }

    return $raw_query === '_locale=site'
        && $query_params === ['_locale' => 'site'];
}

/**
 * Accept exactly one native Store API operation; the route itself still runs
 * through WordPress and WooCommerce validation and permission callbacks.
 */
function bqi_qa_cart_batch_operation($request) {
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
    if (!is_array($content_type)
        || ($content_type['value'] ?? null) !== 'application/json'
        || !bqi_qa_batch_locale_query_is_allowed($request)
        || $request->get_body_params() !== []
        || $request->get_url_params() !== []
        || bqi_qa_json_has_duplicate_object_keys($request->get_body())) {
        return false;
    }

    try {
        $shape = json_decode($request->get_body(), false, 512, JSON_THROW_ON_ERROR);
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

    if (!is_object($shape)
        || !isset($shape->requests)
        || !is_array($shape->requests)
        || count($shape->requests) !== 1
        || !is_object($shape->requests[0])
        || !is_array($decoded)
        || array_keys($decoded) !== ['requests']
        || !is_array($payload)
        || $payload !== $decoded
        || !is_array($effective)
        || array_diff(array_keys($effective), ['requests', '_locale', 'validation'])
        || ($effective['requests'] ?? null) !== ($payload['requests'] ?? null)
        || (array_key_exists('_locale', $effective) && $effective['_locale'] !== 'site')
        || (array_key_exists('_locale', $expected_effective)
            !== array_key_exists('_locale', $effective))
        || (array_key_exists('validation', $effective)
            && $effective['validation'] !== 'normal')
        || !isset($payload['requests'])
        || !is_array($payload['requests'])
        || array_keys($payload['requests']) !== [0]) {
        return false;
    }

    $operation = $payload['requests'][0];
    if (!is_array($operation)
        || array_diff(
            array_keys($operation),
            ['method', 'path', 'data', 'cache', 'body', 'headers']
        )
        || ($operation['method'] ?? null) !== 'POST'
        || !in_array($operation['path'] ?? null, [
            '/wc/store/v1/cart/update-customer',
            '/wc/store/v1/cart/remove-item',
        ], true)
        || !isset($operation['data'])
        || !is_array($operation['data'])
        || !isset($operation['body'])
        || !is_array($operation['body'])
        || $operation['data'] !== $operation['body']
        || !isset($operation['headers'])
        || !is_array($operation['headers'])
        || (array_key_exists('cache', $operation)
            && (!is_string($operation['cache']) || $operation['cache'] !== 'no-store'))) {
        return false;
    }

    // Preserve the original #151 exact remove-item contract. Native customer
    // address validation remains separate; no additional remove fields allowed.
    if ($operation['path'] === '/wc/store/v1/cart/remove-item'
        && (array_keys($operation['body']) !== ['key']
            || !is_string($operation['body']['key'])
            || $operation['body']['key'] === '')) {
        return false;
    }

    if (count($operation['headers']) !== 1) {
        return false;
    }

    $header_name = array_key_first($operation['headers']);
    $nonce = $operation['headers'][$header_name];
    if (strtolower((string) $header_name) !== 'nonce'
        || !is_string($nonce)
        || $nonce === '') {
        return false;
    }

    return [
        'path' => $operation['path'],
        'nonce' => $nonce,
        'body' => $operation['body'],
    ];
}

function bqi_qa_is_allowed_cart_remove_batch($request, $cart, $session) {
    if (!bqi_qa_mp_sandbox_enabled()
        || !bqi_qa_batch_candidate_enabled()
        || !function_exists('wp_verify_nonce')) {
        return false;
    }

    $operation = bqi_qa_cart_batch_operation($request);
    if (!is_array($operation)
        || $operation['path'] !== '/wc/store/v1/cart/remove-item'
        || !wp_verify_nonce($operation['nonce'], 'wc_store_api')
        || !is_object($session)
        || !method_exists($session, 'has_session')
        || !$session->has_session()
        || !method_exists($session, 'get_customer_id')
        || !is_string($session->get_customer_id())
        || $session->get_customer_id() === ''
        || !is_object($cart)
        || !is_a($cart, 'WC_Cart')
        || !method_exists($cart, 'get_cart_contents')) {
        return false;
    }

    $items = $cart->get_cart_contents();
    $key = $operation['body']['key'] ?? null;
    if (!is_array($items)
        || !is_string($key)
        || $key === ''
        || !isset($items[$key])
        || !is_array($items[$key])) {
        return false;
    }

    $product_id = $items[$key]['product_id'] ?? null;
    return is_int($product_id) && in_array($product_id, [10, 11, 12], true);
}

add_filter('pre_http_request', static function ($pre, $args, $url) {
    $parts = wp_parse_url($url);

    if (wp_get_environment_type() === 'staging'
        && is_array($parts)
        && ($parts['scheme'] ?? '') === 'https'
        && strtolower($parts['host'] ?? '') === 'api.mercadopago.com'
        && ($parts['port'] ?? 443) === 443
        && !isset($parts['user'])
        && !isset($parts['pass'])
        && ($args['redirection'] ?? 0) === 0
        && ($args['sslverify'] ?? true) === true) {
        return $pre;
    }

    return new WP_Error('qa_offline', 'Outbound HTTP is disabled in QA');
}, PHP_INT_MAX, 3);
add_filter('pre_wp_mail', '__return_false', PHP_INT_MAX);

add_filter('woocommerce_available_payment_gateways', static function ($gateways) {
    if (!bqi_qa_mp_sandbox_enabled() || !is_array($gateways)) {
        return [];
    }

    return array_intersect_key($gateways, ['woo-mercado-pago-basic' => true]);
}, PHP_INT_MAX);

add_action('woocommerce_store_api_checkout_order_processed', static function ($order) {
    $valid = bqi_qa_mp_sandbox_enabled()
        && is_object($order)
        && method_exists($order, 'get_payment_method')
        && $order->get_payment_method() === 'woo-mercado-pago-basic'
        && method_exists($order, 'get_items')
        && method_exists($order, 'get_total')
        && method_exists($order, 'get_currency')
        && $order->get_currency() === 'COP';

    $items = $valid ? $order->get_items() : [];
    if (!is_array($items) || !$items || (float) $order->get_total() <= 0) {
        $valid = false;
    }

    foreach ($items as $item) {
        $product = is_object($item) && method_exists($item, 'get_product')
            ? $item->get_product()
            : null;
        if (!$product
            || !method_exists($product, 'get_sku')
            || !in_array($product->get_sku(), [
                'QA-SYN-001', 'QA-SYN-002', 'QA-SYN-003',
            ], true)) {
            $valid = false;
        }
    }

    if (!$valid) {
        throw new \Automattic\WooCommerce\StoreApi\Exceptions\RouteException(
            'qa_sandbox_invalid_order',
            'Only synthetic QA orders are allowed.',
            403
        );
    }
}, PHP_INT_MAX);

add_action('woocommerce_after_checkout_validation', static function ($data, $errors) {
    if (bqi_qa_sandbox_checkout_is_allowed($data)) {
        return;
    }

    $errors->add(
        'qa_no_checkout',
        'Only an explicitly approved Mercado Pago sandbox checkout with synthetic QA products is allowed.'
    );
}, PHP_INT_MAX, 2);

add_filter('rest_pre_dispatch', static function ($result, $server, $request) {
    $method = $request->get_method();
    $route = $request->get_route();

    if (in_array($method, ['GET', 'HEAD', 'OPTIONS'], true)) {
        return $result;
    }

    if (wp_get_environment_type() === 'staging'
        && $method === 'POST'
        && in_array($route, [
            '/wc/store/v1/cart/update-item',
            '/wc/store/v1/cart/remove-item',
        ], true)) {
        return $result;
    }

    if (bqi_qa_mp_sandbox_enabled()) {
        if ($method === 'POST'
            && in_array($route, [
                '/wc/store/v1/cart/add-item',
                '/wc/store/v1/cart/update-customer',
                '/wc/store/v1/cart/select-shipping-rate',
                '/wc/store/v1/checkout',
            ], true)) {
            return $result;
        }

        if (in_array($method, ['PUT', 'PATCH'], true)
            && $route === '/wc/store/v1/checkout') {
            return $result;
        }
    }

    if ($method === 'POST' && $route === '/wc/store/v1/batch') {
        $operation = bqi_qa_cart_batch_operation($request);
        $allowed = is_array($operation)
            && function_exists('wp_verify_nonce')
            && wp_verify_nonce($operation['nonce'], 'wc_store_api')
            && bqi_qa_mp_sandbox_enabled()
            && ($operation['path'] === '/wc/store/v1/cart/update-customer'
                || ($operation['path'] === '/wc/store/v1/cart/remove-item'
                    && bqi_qa_batch_candidate_enabled()));

        if ($allowed) {
            return $result;
        }
    }

    return new WP_Error('qa_rest_write_disabled', 'REST writes disabled in QA', ['status' => 403]);
}, PHP_INT_MAX, 3);

add_filter('rest_request_before_callbacks', static function ($response, $handler, $request) {
    if (wp_get_environment_type() !== 'staging'
        || !bqi_qa_mp_sandbox_enabled()
        || !is_object($request)
        || $request->get_method() !== 'POST'
        || $request->get_route() !== '/wc/store/v1/batch') {
        return $response;
    }

    if (is_wp_error($response)) {
        return $response;
    }

    $operation = bqi_qa_cart_batch_operation($request);
    if (!is_array($operation)
        || !function_exists('wp_verify_nonce')
        || !wp_verify_nonce($operation['nonce'], 'wc_store_api')) {
        return new WP_Error('qa_rest_write_disabled', 'Invalid QA batch candidate', ['status' => 403]);
    }

    // The nested Store API request performs its own native session/address
    // validation. Do not load or rewrite the customer/cart here.
    if ($operation['path'] === '/wc/store/v1/cart/update-customer') {
        return $response;
    }

    if ($operation['path'] !== '/wc/store/v1/cart/remove-item'
        || !bqi_qa_batch_candidate_enabled()) {
        return new WP_Error('qa_rest_write_disabled', 'Invalid QA batch candidate', ['status' => 403]);
    }

    try {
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

    $cart->cart_context = 'store-api';
    try {
        $cart->get_cart();
    } catch (Throwable $error) {
        return new WP_Error('qa_rest_write_disabled', 'Unable to hydrate QA cart', ['status' => 403]);
    }

    if (!is_object($woo)
        || !bqi_qa_is_allowed_cart_remove_batch(
            $request,
            $cart,
            $woo->session ?? null
        )) {
        return new WP_Error('qa_rest_write_disabled', 'QA batch cart/session validation failed', ['status' => 403]);
    }

    return $response;
}, PHP_INT_MAX, 3);

add_filter('pre_option_blog_public', static function () { return '0'; }, PHP_INT_MAX);
add_action('wp_body_open', static function () {
    echo '<div role="status" style="background:#7f1d1d;color:#fff;padding:12px;text-align:center">QA — datos sintéticos, sin pagos ni pedidos reales.</div>';
}, 1);

<?php
/**
 * Plugin Name: Bakatá Lightsail QA Guard
 */
defined('ABSPATH') || exit;

function bqi_qa_mp_policy() {
    return [
        'id' => 'bqi-mp-sandbox-v1',
        'environment' => 'staging',
        'site_url' => 'https://qa.bakata.store',
        'application_id' => '6096362535288103',
        'gateway_id' => 'woo-mercado-pago-basic',
        'currency' => 'COP',
        'allowed_skus' => ['QA-SYN-001', 'QA-SYN-002', 'QA-SYN-003'],
        'max_item_quantity' => 3,
        'max_order_total' => 300000,
    ];
}

function bqi_qa_mp_sandbox_enabled() {
    $policy = bqi_qa_mp_policy();
    if (getenv('BQI_QA_MP_SANDBOX_APPROVED') !== '1'
        || getenv('BQI_QA_MP_SANDBOX_POLICY_ID') !== $policy['id']
        || wp_get_environment_type() !== $policy['environment']
        || get_option('siteurl') !== $policy['site_url']
        || !in_array(get_option('_test_user_v1', false), [1, '1', true], true)
        || (string) get_option('_mp_client_id', '') !== $policy['application_id']
        || get_option('checkbox_checkout_test_mode', '') !== 'yes') {
        return false;
    }

    // Test access tokens can use APP_USR- just like production tokens. Trust
    // only the selected test option under explicit test mode, require a token
    // shape, and reject an exact collision with the production option.
    $test_token = get_option('_mp_access_token_test', '');
    $production_token = get_option('_mp_access_token_prod', '');
    return is_string($test_token)
        && preg_match('/\A(?:APP_USR|TEST)-[A-Za-z0-9_-]{16,512}\z/D', $test_token) === 1
        && (!is_string($production_token)
            || $production_token === ''
            || !hash_equals($production_token, $test_token));
}

/**
 * Public callback approval is separate from checkout approval. It is never
 * enabled by the checkout token alone and requires an out-of-repository secret.
 */
function bqi_qa_mp_webhook_enabled() {
    $secret = getenv('BQI_QA_MP_WEBHOOK_SECRET');
    return bqi_qa_mp_sandbox_enabled() === true
        && getenv('BQI_QA_MP_WEBHOOK_APPROVED') === '1'
        && getenv('BQI_QA_MP_WEBHOOK_POLICY_ID') === 'bqi-mp-webhook-v1'
        && is_string($secret)
        && strlen($secret) >= 32
        && strlen($secret) <= 4096;
}

function bqi_qa_synthetic_cart_is_valid($cart) {
    $policy = bqi_qa_mp_policy();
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
            || !in_array($product->get_sku(), $policy['allowed_skus'], true)
            || !is_numeric($quantity)
            || (float) $quantity < 1
            || (float) $quantity > $policy['max_item_quantity']
            || floor((float) $quantity) !== (float) $quantity) {
            return false;
        }
    }

    return true;
}

function bqi_qa_sandbox_checkout_is_allowed($data) {
    $policy = bqi_qa_mp_policy();
    if (!bqi_qa_mp_sandbox_enabled()
        || !is_array($data)
        || ($data['payment_method'] ?? null) !== $policy['gateway_id']
        || !function_exists('get_woocommerce_currency')
        || get_woocommerce_currency() !== $policy['currency']
        || !function_exists('WC')) {
        return false;
    }

    $woo = WC();
    $cart = is_object($woo) ? ($woo->cart ?? null) : null;
    if (!bqi_qa_synthetic_cart_is_valid($cart)
        || !method_exists($cart, 'get_total')) {
        return false;
    }

    $total = $cart->get_total('edit');
    return is_numeric($total)
        && (float) $total > 0
        && (float) $total <= $policy['max_order_total'];
}

function bqi_qa_mp_authorization_is_test_token($args) {
    if (!is_array($args) || !isset($args['headers']) || !is_array($args['headers'])) {
        return false;
    }

    $authorization = [];
    foreach ($args['headers'] as $name => $value) {
        if (is_int($name)) {
            $header = (string) $value;
            $separator = strpos($header, ':');
            if ($separator === false) {
                return false;
            }
            $name = trim(substr($header, 0, $separator));
            $value = trim(substr($header, $separator + 1));
        }
        if (strtolower((string) $name) === 'authorization') {
            $authorization[] = $value;
        }
    }

    $token = get_option('_mp_access_token_test', '');
    return count($authorization) === 1
        && is_string($token)
        && is_string($authorization[0])
        && hash_equals('Bearer ' . $token, $authorization[0]);
}

function bqi_qa_mp_refund_payment_ids() {
    $raw = getenv('BQI_QA_MP_REFUND_PAYMENT_IDS');
    if (!is_string($raw) || $raw === '') {
        return [];
    }

    $ids = explode(',', $raw);
    if (count($ids) > 2) {
        return [];
    }
    foreach ($ids as $id) {
        if (!is_string($id) || preg_match('/\A[1-9][0-9]{0,31}\z/D', $id) !== 1) {
            return [];
        }
    }
    return count(array_unique($ids, SORT_STRING)) === count($ids) ? $ids : [];
}

function bqi_qa_mp_refund_enabled() {
    if (bqi_qa_mp_sandbox_enabled() !== true
        || getenv('BQI_QA_MP_REFUND_APPROVED') !== '1'
        || getenv('BQI_QA_MP_REFUND_POLICY_ID') !== 'bqi-mp-refund-v1') {
        return false;
    }

    $paymentIds = bqi_qa_mp_refund_payment_ids();
    $maximum = getenv('BQI_QA_MP_REFUND_MAX_AMOUNT');
    $expiresAt = getenv('BQI_QA_MP_REFUND_EXPIRES_AT');
    if (!$paymentIds
        || !is_string($maximum)
        || preg_match('/\A[1-9][0-9]{0,5}\z/D', $maximum) !== 1
        || (int) $maximum > bqi_qa_mp_policy()['max_order_total']
        || !is_string($expiresAt)
        || preg_match('/\A[1-9][0-9]{9}\z/D', $expiresAt) !== 1) {
        return false;
    }

    $remaining = (int) $expiresAt - time();
    return $remaining > 0 && $remaining <= 14400;
}

function bqi_qa_mp_refund_headers($args) {
    if (!is_array($args['headers'] ?? null)) {
        return null;
    }

    $headers = [];
    foreach ($args['headers'] as $name => $value) {
        if (is_int($name)) {
            if (!is_string($value) || strpos($value, ':') === false) {
                return null;
            }
            [$name, $value] = explode(':', $value, 2);
        }
        if (!is_string($name) || !is_string($value)) {
            return null;
        }
        $name = strtolower(trim($name));
        $value = trim($value);
        if ($name === ''
            || $value === ''
            || preg_match('/[\r\n]/', $name . $value) === 1
            || array_key_exists($name, $headers)) {
            return null;
        }
        $headers[$name] = $value;
    }

    $expected = [
        'authorization',
        'content-type',
        'x-idempotency-key',
        'x-platform-id',
        'x-product-id',
    ];
    $actual = array_keys($headers);
    sort($expected);
    sort($actual);
    return $actual === $expected
        && bqi_qa_mp_authorization_is_test_token($args)
        && $headers['content-type'] === 'application/json'
        && preg_match('/\A[a-f0-9]{64}\z/D', $headers['x-idempotency-key']) === 1
        && preg_match('/\A[A-Za-z0-9._-]{1,128}\z/D', $headers['x-platform-id']) === 1
        && preg_match('/\A[A-Za-z0-9._-]{1,128}\z/D', $headers['x-product-id']) === 1
        ? $headers
        : null;
}

/**
 * Optional one-path sandbox refund egress. The payment IDs, amount cap and
 * short expiry must be explicitly set for a separately approved test window.
 */
function bqi_qa_mp_refund_request_is_allowed($args, $url) {
    $headers = is_array($args) ? bqi_qa_mp_refund_headers($args) : null;
    if (!bqi_qa_mp_refund_enabled()
        || !is_array($args)
        || !is_string($url)
        || !is_array($headers)
        || ($args['method'] ?? null) !== 'POST'
        || ($args['redirection'] ?? null) !== 0
        || ($args['sslverify'] ?? true) !== true
        || ($args['reject_unsafe_urls'] ?? null) !== true
        || ($args['timeout'] ?? null) !== 30
        || ($args['user-agent'] ?? null) !== 'platform:v1-whitelabel,type:mp_sdk'
        || ($args['data_format'] ?? null) !== 'body'
        || ($args['blocking'] ?? true) !== true
        || ($args['cookies'] ?? []) !== []
        || ($args['stream'] ?? false) !== false
        || !is_string($args['body'] ?? null)
        || strlen($args['body']) > 1024
        || bqi_qa_json_has_duplicate_object_keys($args['body'])) {
        return false;
    }

    $parts = wp_parse_url($url);
    if (!is_array($parts)
        || ($parts['scheme'] ?? '') !== 'https'
        || strtolower((string) ($parts['host'] ?? '')) !== 'api.mercadopago.com'
        || !in_array($parts['port'] ?? 443, [443], true)
        || isset($parts['user'])
        || isset($parts['pass'])
        || isset($parts['fragment'])
        || isset($parts['query'])) {
        return false;
    }

    if (preg_match(
        '#\A/ppcore/prod/transaction/v1/payments/([1-9][0-9]{0,31})/refund\z#D',
        $parts['path'] ?? '',
        $matches
    ) !== 1
        || !in_array($matches[1], bqi_qa_mp_refund_payment_ids(), true)) {
        return false;
    }

    try {
        $payload = json_decode($args['body'], true, 8, JSON_THROW_ON_ERROR);
    } catch (Throwable $error) {
        return false;
    }
    if (!is_array($payload)
        || count($payload) !== 2
        || !array_key_exists('amount', $payload)
        || !array_key_exists('metadata', $payload)
        || (!is_int($payload['amount']) && !is_float($payload['amount']))
        || !is_finite((float) $payload['amount'])
        || floor((float) $payload['amount']) !== (float) $payload['amount']
        || (float) $payload['amount'] < 1
        || (float) $payload['amount'] > (int) getenv('BQI_QA_MP_REFUND_MAX_AMOUNT')
        || !is_array($payload['metadata'])
        || !array_key_exists('origin', $payload['metadata'])
        || $payload['metadata']['origin'] !== 'painel_woocommerce') {
        return false;
    }

    $metadata = $payload['metadata'];
    if (count($metadata) === 2
        && (!array_key_exists('reason', $metadata)
            || $metadata['reason'] !== 'BQI QA sandbox refund test')) {
        return false;
    }
    if (count($metadata) !== 1 && count($metadata) !== 2) {
        return false;
    }

    // Reserve the first exact refund request per authorized payment ID. Only
    // a byte-identical retry with the same provider idempotency key may pass;
    // changed amount/reason/key requires canonical reconciliation and a new
    // owner-approved payment ID. Persist only a digest, never the token/body.
    $reservationKey = '_bqi_qa_mp_refund_' . $matches[1];
    $fingerprint = hash(
        'sha256',
        $url . "\n" . $args['body'] . "\n" . $headers['x-idempotency-key']
    );
    $reserved = get_option($reservationKey, false);
    if ($reserved === false && function_exists('add_option')) {
        if (add_option($reservationKey, $fingerprint, '', 'no')) {
            return true;
        }
        $reserved = get_option($reservationKey, false);
    }
    return is_string($reserved) && hash_equals($reserved, $fingerprint);
}

/**
 * Keep server-side provider access inside the reviewed Checkout Pro v8.11.0
 * contract. Refunds are denied unless the separate, expiring refund policy
 * authorizes the exact native refund request.
 */
function bqi_qa_mp_api_request_is_allowed($args, $url) {
    if (bqi_qa_mp_refund_request_is_allowed($args, $url)) {
        return true;
    }
    if (!bqi_qa_mp_sandbox_enabled()
        || !is_array($args)
        || !is_string($url)
        || !bqi_qa_mp_authorization_is_test_token($args)) {
        return false;
    }

    $parts = wp_parse_url($url);
    if (!is_array($parts)
        || ($parts['scheme'] ?? '') !== 'https'
        || strtolower((string) ($parts['host'] ?? '')) !== 'api.mercadopago.com'
        || !in_array($parts['port'] ?? 443, [443], true)
        || isset($parts['user'])
        || isset($parts['pass'])
        || isset($parts['fragment'])
        || ($args['redirection'] ?? null) !== 0
        // WordPress HTTP defaults sslverify to true; the reviewed native SDK
        // sets redirection=0 but leaves sslverify at that secure default.
        || ($args['sslverify'] ?? true) !== true) {
        return false;
    }

    $method = strtoupper((string) ($args['method'] ?? 'GET'));
    $path = $parts['path'] ?? '';
    $query = $parts['query'] ?? '';
    if ($query !== '' && !is_string($query)) {
        return false;
    }

    if ($method === 'GET'
        && $query === ''
        && in_array($path, ['/users/me'], true)) {
        return true;
    }
    if ($method === 'POST'
        && $query === ''
        && $path === '/v1/asgard/preferences') {
        return true;
    }
    if ($method === 'GET'
        && $query === ''
        && preg_match('#\A/merchant_orders/[0-9]{1,32}\z#D', $path) === 1) {
        return true;
    }
    if ($method === 'GET'
        && $query === ''
        && preg_match('#\A/v1/payments/[0-9]{1,32}\z#D', $path) === 1) {
        return true;
    }
    return $method === 'GET'
        && $path === '/merchant_orders/search'
        && preg_match('/\Apreference_id=[A-Za-z0-9_-]{1,128}\z/D', $query) === 1;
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
    if (bqi_qa_mp_api_request_is_allowed($args, $url)) {
        return $pre;
    }

    return new WP_Error('qa_offline', 'Outbound HTTP is disabled or outside the approved Mercado Pago sandbox policy in QA');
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
    $policy = bqi_qa_mp_policy();
    $total = $valid ? $order->get_total('edit') : null;
    if (!is_array($items)
        || !$items
        || !is_numeric($total)
        || (float) $total <= 0
        || (float) $total > $policy['max_order_total']) {
        $valid = false;
    }

    foreach ($items as $item) {
        $product = is_object($item) && method_exists($item, 'get_product')
            ? $item->get_product()
            : null;
        $quantity = is_object($item) && method_exists($item, 'get_quantity')
            ? $item->get_quantity()
            : null;
        if (!$product
            || !method_exists($product, 'get_sku')
            || !in_array($product->get_sku(), $policy['allowed_skus'], true)
            || !is_numeric($quantity)
            || (float) $quantity < 1
            || (float) $quantity > $policy['max_item_quantity']
            || floor((float) $quantity) !== (float) $quantity) {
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

    if ($method === 'POST'
        && $route === '/bakata/v1/mercadopago/payment'
        && function_exists('bqi_qa_mp_webhook_enabled')
        && bqi_qa_mp_webhook_enabled()) {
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

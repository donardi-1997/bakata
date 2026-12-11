<?php
/**
 * Plugin Name: Bakatá Mercado Pago Checkout Pro sandbox guard
 * Description: Localhost-only fail-closed guard for the official Mercado Pago plugin sandbox.
 *
 * This file is part of the isolated local sandbox. It never enables production
 * checkout: payments stay unavailable until the linked seller is verified as a
 * Mercado Pago test user, test mode is forced, and only test credentials are
 * selected. It never prints or logs credentials.
 */
defined('ABSPATH') || exit;

const BAKATA_MP_SANDBOX_GATEWAY = 'woo-mercado-pago-basic';
const BAKATA_MP_SANDBOX_SKUS = ['QA-SYN-001', 'QA-SYN-002', 'QA-SYN-003'];
const BAKATA_MP_SANDBOX_MAX_QUANTITY = 3;
const BAKATA_MP_SANDBOX_MAX_TOTAL = 300000;
const BAKATA_MP_SANDBOX_LINKING_TRANSIENT = 'bakata_mp_sandbox_linking';
const BAKATA_MP_SANDBOX_SELLER_PROOF = 'bakata_mp_sandbox_seller_proof';
const BAKATA_MP_SANDBOX_SELLER_PROOF_TTL = 900;

function bakata_mp_sandbox_host_is_local(): bool
{
    $parts = wp_parse_url(home_url('/'));
    return is_array($parts)
        && in_array($parts['scheme'] ?? '', ['http', 'https'], true)
        && in_array(strtolower((string) ($parts['host'] ?? '')), ['localhost', '127.0.0.1'], true);
}

/**
 * Credential state as booleans only. Tokens never leave this function.
 *
 * @return array{ready:bool,test_mode:bool,test_user:bool,has_test_token:bool,token_collision:bool}
 */
function bakata_mp_sandbox_identity(): array
{
    $testToken = get_option('_mp_access_token_test', '');
    $productionToken = get_option('_mp_access_token_prod', '');
    $hasTestToken = is_string($testToken)
        && preg_match('/\A(?:APP_USR|TEST)-[A-Za-z0-9_-]{16,512}\z/D', $testToken) === 1;
    $tokenCollision = $hasTestToken
        && is_string($productionToken)
        && $productionToken !== ''
        && hash_equals($productionToken, $testToken);

    return [
        'ready' => false,
        'test_mode' => get_option('checkbox_checkout_test_mode', '') === 'yes',
        'test_user' => in_array(get_option('_test_user_v1', false), [1, '1', true], true),
        'has_test_token' => $hasTestToken,
        'token_collision' => $tokenCollision,
    ];
}

function bakata_mp_sandbox_configured(): bool
{
    $identity = bakata_mp_sandbox_identity();
    return bakata_mp_sandbox_host_is_local()
        && $identity['test_mode']
        && $identity['test_user']
        && $identity['has_test_token']
        && !$identity['token_collision'];
}

/** A proof is bound to the selected token and application configuration. */
function bakata_mp_sandbox_proof_binding(): string
{
    return hash_hmac('sha256', serialize([
        get_option('_mp_access_token_test', ''),
        get_option('_mp_client_id', ''),
        (string) getenv('BAKATA_MP_EXPECTED_SELLER_ID'),
    ]), wp_salt('auth'));
}

function bakata_mp_sandbox_seller_valid(array $seller): bool
{
    $id = (string) ($seller['id'] ?? '');
    $tags = $seller['tags'] ?? [];
    $expected = (string) getenv('BAKATA_MP_EXPECTED_SELLER_ID');
    return preg_match('/\A[1-9][0-9]{0,31}\z/D', $id) === 1
        && ($seller['site_id'] ?? '') === 'MCO'
        && is_array($tags) && in_array('test_user', $tags, true)
        && ($expected === '' || hash_equals($expected, $id));
}

function bakata_mp_sandbox_ready(): bool
{
    if (!bakata_mp_sandbox_configured()) {
        return false;
    }
    $proof = get_transient(BAKATA_MP_SANDBOX_SELLER_PROOF);
    return is_array($proof) && is_string($proof['binding'] ?? null)
        && is_int($proof['expires_at'] ?? null) && $proof['expires_at'] > time()
        && hash_equals(bakata_mp_sandbox_proof_binding(), $proof['binding']);
}

/** Extract a single bearer value for the egress contract; never log it. */
function bakata_mp_sandbox_bearer(array $args): ?string
{
    $headers = $args['headers'] ?? [];
    if (!is_array($headers)) {
        return null;
    }
    $authorization = [];
    foreach ($headers as $name => $value) {
        if (is_string($name) && strtolower($name) === 'authorization') {
            $authorization[] = (string) $value;
        }
    }
    if (count($authorization) !== 1
        || preg_match('/\ABearer ((?:APP_USR|TEST)-[A-Za-z0-9_-]{16,512})\z/D', $authorization[0], $match) !== 1) {
        return null;
    }
    return $match[1];
}

function bakata_mp_sandbox_token_is_test(?string $bearer): bool
{
    $testToken = get_option('_mp_access_token_test', '');
    return is_string($bearer) && is_string($testToken) && $testToken !== ''
        && hash_equals($testToken, $bearer);
}

function bakata_mp_sandbox_linking_is_open(): bool
{
    return get_transient(BAKATA_MP_SANDBOX_LINKING_TRANSIENT) === 1;
}

/**
 * Exact Mercado Pago egress contract for the local sandbox.
 *
 * Linking endpoints are allowed without a token because the official plugin
 * exchanges an integration id for credentials there. Every other call must use
 * the selected test token, and refunds additionally require an explicit local
 * opt-in. The host, TLS, redirect and method/path checks are always enforced.
 */
function bakata_mp_sandbox_http_allowed(array $args, string $url): bool
{
    if (!bakata_mp_sandbox_host_is_local()) {
        return false;
    }
    $parts = wp_parse_url($url);
    if (!is_array($parts)
        || ($parts['scheme'] ?? '') !== 'https'
        || strtolower((string) ($parts['host'] ?? '')) !== 'api.mercadopago.com'
        || !in_array($parts['port'] ?? 443, [443], true)
        || isset($parts['user']) || isset($parts['pass']) || isset($parts['fragment'])
        || ($args['redirection'] ?? null) !== 0
        || ($args['sslverify'] ?? true) !== true
        || ($args['reject_unsafe_urls'] ?? null) !== true) {
        return false;
    }

    $method = strtoupper((string) ($args['method'] ?? 'GET'));
    $path = (string) ($parts['path'] ?? '');
    $query = (string) ($parts['query'] ?? '');
    $bearer = bakata_mp_sandbox_bearer($args);

    // Native account linking performed by the operator in the browser.
    if ($method === 'POST'
        && $query === ''
        && $path === '/ppcore/prod/configurations-api/onboarding/v1/integration') {
        delete_transient(BAKATA_MP_SANDBOX_SELLER_PROOF);
        set_transient(BAKATA_MP_SANDBOX_LINKING_TRANSIENT, 1, 10 * MINUTE_IN_SECONDS);
        return true;
    }
    if ($method === 'GET'
        && preg_match('#\A/ppcore/prod/configurations-api/onboarding/v1/integration/[A-Za-z0-9_-]{1,64}\z#D', $path) === 1
        && preg_match('/\Acode_verifier=[A-Za-z0-9._~-]{16,128}\z/D', $query) === 1) {
        delete_transient(BAKATA_MP_SANDBOX_SELLER_PROOF);
        set_transient(BAKATA_MP_SANDBOX_LINKING_TRANSIENT, 1, 10 * MINUTE_IN_SECONDS);
        return true;
    }

    // During the short linking exchange the plugin validates the credentials it
    // just received and reads the seller identity. Read-only, exact paths only.
    if (bakata_mp_sandbox_linking_is_open()) {
        if ($method === 'GET' && $query === '' && $path === '/users/me') {
            return $bearer !== null;
        }
        if ($method === 'GET' && $path === '/plugins-credentials-wrapper/credentials') {
            return $bearer !== null
                || preg_match('/\Apublic_key=(?:APP_USR|TEST)-[A-Za-z0-9_-]{8,256}\z/D', $query) === 1;
        }
    }

    if (!bakata_mp_sandbox_configured() || !bakata_mp_sandbox_token_is_test($bearer)) {
        return false;
    }
    // Read-only verification must remain possible before payment admission.
    if ($method === 'GET' && $query === '' && $path === '/users/me') {
        return true;
    }
    if (!bakata_mp_sandbox_ready()) {
        return false;
    }

    if ($method === 'GET'
        && $path === '/plugins-credentials-wrapper/credentials'
        && preg_match('/\Apublic_key=(?:APP_USR|TEST)-[A-Za-z0-9_-]{8,256}\z/D', $query) === 1) {
        return true;
    }
    if ($method === 'POST' && $query === '' && $path === '/v1/asgard/preferences') {
        return true;
    }
    if ($method === 'GET'
        && $query === ''
        && preg_match('#\A/v1/payments/[1-9][0-9]{0,31}\z#D', $path) === 1) {
        return true;
    }
    if ($method === 'GET'
        && $query === ''
        && preg_match('#\A/merchant_orders/[1-9][0-9]{0,31}\z#D', $path) === 1) {
        return true;
    }
    if ($method === 'GET'
        && $path === '/merchant_orders/search'
        && preg_match('/\Apreference_id=[A-Za-z0-9_-]{1,128}\z/D', $query) === 1) {
        return true;
    }

    // Refunds are sandbox-only and opt-in for this local environment.
    return getenv('BAKATA_MP_SANDBOX_REFUNDS') === '1'
        && $method === 'POST'
        && $query === ''
        && preg_match('#\A/ppcore/prod/transaction/v1/payments/[1-9][0-9]{0,31}/refund\z#D', $path) === 1;
}

add_filter('pre_http_request', static function ($pre, $args, $url) {
    if (bakata_mp_sandbox_http_allowed(is_array($args) ? $args : [], (string) $url)) {
        return $pre;
    }
    return new WP_Error(
        'bakata_mp_sandbox_offline',
        'Outbound HTTP is outside the local Mercado Pago sandbox policy.'
    );
}, PHP_INT_MAX, 3);

add_filter('pre_wp_mail', '__return_false', PHP_INT_MAX);

// The sandbox always runs in test mode with plugin debug logging disabled.
add_filter('pre_option_checkbox_checkout_test_mode', static fn () => 'yes', PHP_INT_MAX);
add_filter('pre_update_option_checkbox_checkout_test_mode', static fn () => 'yes', PHP_INT_MAX);
add_filter('pre_option__mp_debug_mode', static fn () => 'no', PHP_INT_MAX);
add_filter('pre_update_option__mp_debug_mode', static fn () => 'no', PHP_INT_MAX);

function bakata_mp_sandbox_cart_is_valid($cart): bool
{
    if (!is_object($cart) || !is_a($cart, 'WC_Cart') || !method_exists($cart, 'get_cart')) {
        return false;
    }
    $items = $cart->get_cart();
    if (!is_array($items) || $items === []) {
        return false;
    }
    foreach ($items as $item) {
        $product = is_array($item) ? ($item['data'] ?? null) : null;
        $quantity = is_array($item) ? ($item['quantity'] ?? null) : null;
        if (!is_object($product)
            || !method_exists($product, 'get_sku')
            || !in_array($product->get_sku(), BAKATA_MP_SANDBOX_SKUS, true)
            || !is_numeric($quantity)
            || (float) $quantity < 1
            || (float) $quantity > BAKATA_MP_SANDBOX_MAX_QUANTITY
            || floor((float) $quantity) !== (float) $quantity) {
            return false;
        }
    }
    $total = $cart->get_total('edit');
    return is_numeric($total) && (float) $total > 0 && (float) $total <= BAKATA_MP_SANDBOX_MAX_TOTAL;
}

add_filter('woocommerce_available_payment_gateways', static function ($gateways) {
    if (!bakata_mp_sandbox_ready() || !is_array($gateways)) {
        return [];
    }
    return array_intersect_key($gateways, [BAKATA_MP_SANDBOX_GATEWAY => true]);
}, PHP_INT_MAX);

add_action('woocommerce_after_checkout_validation', static function ($data, $errors) {
    if (bakata_mp_sandbox_ready()
        && is_array($data)
        && ($data['payment_method'] ?? null) === BAKATA_MP_SANDBOX_GATEWAY
        && function_exists('WC')
        && WC()->cart instanceof WC_Cart
        && bakata_mp_sandbox_cart_is_valid(WC()->cart)
        && get_woocommerce_currency() === 'COP') {
        return;
    }
    $errors->add(
        'bakata_mp_sandbox_checkout',
        'Solo se permite un checkout sandbox de Mercado Pago con productos QA sintéticos y la cuenta de prueba verificada.'
    );
}, PHP_INT_MAX, 2);

add_action('woocommerce_store_api_checkout_order_processed', static function ($order) {
    $items = is_object($order) && method_exists($order, 'get_items') ? $order->get_items() : [];
    $total = is_object($order) && method_exists($order, 'get_total') ? $order->get_total('edit') : null;
    $valid = bakata_mp_sandbox_ready()
        && is_object($order)
        && method_exists($order, 'get_payment_method')
        && $order->get_payment_method() === BAKATA_MP_SANDBOX_GATEWAY
        && method_exists($order, 'get_currency')
        && $order->get_currency() === 'COP'
        && is_array($items)
        && $items !== []
        && is_numeric($total)
        && (float) $total > 0
        && (float) $total <= BAKATA_MP_SANDBOX_MAX_TOTAL;
    foreach ($items as $item) {
        $product = is_object($item) && method_exists($item, 'get_product') ? $item->get_product() : null;
        $quantity = is_object($item) && method_exists($item, 'get_quantity') ? $item->get_quantity() : null;
        if (!$product
            || !method_exists($product, 'get_sku')
            || !in_array($product->get_sku(), BAKATA_MP_SANDBOX_SKUS, true)
            || !is_numeric($quantity)
            || (float) $quantity < 1
            || (float) $quantity > BAKATA_MP_SANDBOX_MAX_QUANTITY
            || floor((float) $quantity) !== (float) $quantity) {
            $valid = false;
        }
    }
    if (!$valid) {
        throw new \Automattic\WooCommerce\StoreApi\Exceptions\RouteException(
            'bakata_mp_sandbox_invalid_order',
            'Only synthetic Mercado Pago sandbox orders are allowed.',
            403
        );
    }
}, PHP_INT_MAX);

add_action('admin_notices', static function () {
    if (!current_user_can('manage_options')) {
        return;
    }
    $screen = function_exists('get_current_screen') ? get_current_screen() : null;
    $allowed = ['dashboard', 'woocommerce_page_mercadopago-settings', 'woocommerce_page_wc-settings'];
    if (!$screen || !in_array($screen->id, $allowed, true)) {
        return;
    }
    $identity = bakata_mp_sandbox_identity();
    $ready = bakata_mp_sandbox_ready();
    $class = $ready ? 'notice notice-success' : 'notice notice-error';
    $seller = $ready ? 'test_user verificado por API' : 'vendedor de prueba NO verificado por API';
    $message = sprintf(
        'Mercado Pago sandbox local: %s; modo prueba %s; token de prueba %s; colisión con producción %s. %s',
        $seller,
        $identity['test_mode'] ? 'forzado' : 'NO',
        $identity['has_test_token'] ? 'presente' : 'ausente',
        $identity['token_collision'] ? 'SÍ' : 'no',
        $ready ? 'Pagos sandbox habilitados solo para productos QA-SYN.' : 'Pagos deshabilitados hasta vincular y ejecutar verify-seller (vigencia 15 minutos).'
    );
    echo '<div class="' . esc_attr($class) . '"><p>' . esc_html($message) . '</p></div>';
});

if (defined('WP_CLI') && WP_CLI) {
    WP_CLI::add_command('mp-sandbox-status', static function () {
        $identity = bakata_mp_sandbox_identity();
        $settings = get_option('woocommerce_' . BAKATA_MP_SANDBOX_GATEWAY . '_settings', []);
        WP_CLI::line(wp_json_encode([
            'host_is_local' => bakata_mp_sandbox_host_is_local(),
            'ready' => bakata_mp_sandbox_ready(),
            'test_mode' => $identity['test_mode'],
            'test_user' => $identity['test_user'],
            'has_test_token' => $identity['has_test_token'],
            'token_collision' => $identity['token_collision'],
            'production_credentials_present' => get_option('_mp_access_token_prod', '') !== '',
            'application_id' => (string) get_option('_mp_client_id', ''),
            'site_id' => (string) get_option('_site_id_v1', ''),
            'collector_id' => (string) get_option('_collector_id_v1', ''),
            'gateway_enabled' => is_array($settings) && ($settings['enabled'] ?? 'no') === 'yes',
            'debug_mode' => (string) get_option('_mp_debug_mode', ''),
        ], JSON_UNESCAPED_SLASHES));
    });

    WP_CLI::add_command('mp-sandbox-verify-seller', static function () {
        delete_transient(BAKATA_MP_SANDBOX_SELLER_PROOF);
        if (!bakata_mp_sandbox_configured()) {
            WP_CLI::error('Sandbox identity is not configured (test mode, test user or test token missing).');
        }
        $binding = bakata_mp_sandbox_proof_binding();
        $response = wp_remote_get('https://api.mercadopago.com/users/me', [
            'timeout' => 20,
            'redirection' => 0,
            'sslverify' => true,
            'reject_unsafe_urls' => true,
            'headers' => [
                'Authorization' => 'Bearer ' . get_option('_mp_access_token_test', ''),
            ],
        ]);
        if (is_wp_error($response)) {
            WP_CLI::error('Seller verification transport failed: ' . $response->get_error_code());
        }
        $status = (int) wp_remote_retrieve_response_code($response);
        $data = json_decode((string) wp_remote_retrieve_body($response), true);
        if ($status !== 200 || !is_array($data)) {
            WP_CLI::error('Seller verification returned HTTP ' . $status . '.');
        }
        $tags = is_array($data['tags'] ?? null) ? $data['tags'] : [];
        $expected = (string) getenv('BAKATA_MP_EXPECTED_SELLER_ID');
        $observed = (string) ($data['id'] ?? '');
        WP_CLI::line(wp_json_encode([
            'id' => $observed,
            'site_id' => (string) ($data['site_id'] ?? ''),
            'tags' => array_values(array_map('strval', $tags)),
            'test_user' => in_array('test_user', $tags, true),
            'expected_match' => $expected === '' ? null : hash_equals($expected, $observed),
        ], JSON_UNESCAPED_SLASHES));
        if (!bakata_mp_sandbox_seller_valid($data)) {
            WP_CLI::error('Seller is not a verified Colombian test identity or expected seller does not match.');
        }
        if (!bakata_mp_sandbox_configured() || !hash_equals($binding, bakata_mp_sandbox_proof_binding())) {
            WP_CLI::error('Seller configuration changed during verification.');
        }
        if (!set_transient(BAKATA_MP_SANDBOX_SELLER_PROOF, [
            'binding' => $binding,
            'expires_at' => time() + BAKATA_MP_SANDBOX_SELLER_PROOF_TTL,
        ], BAKATA_MP_SANDBOX_SELLER_PROOF_TTL)) {
            WP_CLI::error('Seller verification proof could not be persisted.');
        }
    });
}

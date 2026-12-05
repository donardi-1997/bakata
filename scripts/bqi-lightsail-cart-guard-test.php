<?php
// Offline contract tests for the real MU plugin; no WordPress or AWS calls.
define('ABSPATH', __DIR__);

$hooks = [];
$environment = 'staging';
$currency = 'COP';
$fixtureTestToken = 'APP_USR-3898725550-test-fixture-token-0123456789';
putenv('BQI_QA_MP_SANDBOX_APPROVED=1');
putenv('BQI_QA_MP_SANDBOX_POLICY_ID=bqi-mp-sandbox-v1');
putenv('BQI_QA_MP_WEBHOOK_APPROVED=1');
putenv('BQI_QA_MP_WEBHOOK_POLICY_ID=bqi-mp-webhook-v1');
putenv('BQI_QA_MP_WEBHOOK_SECRET=fixture-secret-for-offline-tests-only-0123456789');
putenv('BQI_QA_MP_REFUND_APPROVED=0');
putenv('BQI_QA_MP_REFUND_POLICY_ID=bqi-mp-refund-v1');
putenv('BQI_QA_MP_REFUND_PAYMENT_IDS=');
putenv('BQI_QA_MP_REFUND_MAX_AMOUNT=0');
putenv('BQI_QA_MP_REFUND_EXPIRES_AT=0');
$options = [
    'siteurl' => 'https://qa.bakata.store',
    '_test_user_v1' => '1',
    '_mp_client_id' => '6096362535288103',
    'checkbox_checkout_test_mode' => 'yes',
    '_mp_access_token_test' => $fixtureTestToken,
    '_mp_access_token_prod' => 'APP_USR-production-fixture-token',
];
$assertions = 0;
$action_count = ['woocommerce_load_cart_from_session' => 1];
$woo = null;
$fixtureLoadMode = 'none';
$nonceChecks = [];

function add_filter($hook, $callback, $priority = 10, $args = 1) {
    global $hooks;
    $hooks[$hook] = $callback;
}
function add_action($hook, $callback, $priority = 10, $args = 1) {
    add_filter($hook, $callback, $priority, $args);
}
function wp_get_environment_type() {
    global $environment;
    return $environment;
}
function get_option($name, $default = false) {
    global $options;
    return array_key_exists($name, $options) ? $options[$name] : $default;
}
function add_option($name, $value, $deprecated = '', $autoload = 'yes') {
    global $options;
    if (array_key_exists($name, $options)) {
        return false;
    }
    $options[$name] = $value;
    return true;
}
function get_woocommerce_currency() {
    global $currency;
    return $currency;
}
function __return_false() {
    return false;
}
function wp_parse_url($url) {
    return parse_url($url);
}
function wp_verify_nonce($nonce, $action) {
    global $nonceChecks, $woo, $action_count;
    $nonceChecks[] = [
        'loaded' => ($action_count['woocommerce_load_cart_from_session'] ?? 0) > 0,
        'hydrated' => isset($woo->cart) && $woo->cart instanceof HydrationCart && $woo->cart->hydrated,
    ];
    return $nonce === 'valid-nonce' && $action === 'wc_store_api';
}
function is_wp_error($value) {
    return $value instanceof WP_Error;
}
function did_action($hook) {
    global $action_count;
    return $action_count[$hook] ?? 0;
}
function wc_load_cart() {
    global $action_count, $fixtureLoadMode, $woo;
    if ($fixtureLoadMode === 'throw') { throw new RuntimeException('synthetic load failure'); }
    $action_count['woocommerce_load_cart_from_session'] = ($action_count['woocommerce_load_cart_from_session'] ?? 0) + 1;
    if ($fixtureLoadMode !== 'none') {
        $items = [$fixtureLoadMode === 'foreign' ? 'foreign-key' : 'synthetic-cart-key' => ['product_id' => $fixtureLoadMode === 'wrong-product' ? 999 : 10]];
        $woo = (object) [
            'cart' => new HydrationCart($items, $fixtureLoadMode === 'hydrate-throw'),
            'session' => new FixtureSession($fixtureLoadMode !== 'no-session', $fixtureLoadMode === 'no-session' ? '' : 'qa-session'),
        ];
    }
}
function WC() {
    global $woo;
    return $woo;
}

class WP_Error {
    public function __construct(public $code, public $message, public $data = []) {}
}
class CheckoutErrors {
    public $codes = [];
    public function add($code, $message) {
        $this->codes[] = $code;
    }
}
class Request {
    public function __construct(
        private $method = 'GET',
        private $route = '/',
        private $body = '',
        private $queryParams = [],
        private $serverParams = [],
        private $jsonParams = [],
        private $effectiveParams = [],
        private $contentType = ['value' => 'application/json'],
        private $bodyParams = [],
        private $urlParams = []
    ) {}
    public function get_method() { return $this->method; }
    public function get_route() { return $this->route; }
    public function get_body() { return $this->body; }
    public function get_query_params() { return $this->queryParams; }
    public function get_server_params() { return $this->serverParams; }
    public function get_json_params() { return $this->jsonParams; }
    public function get_params() { return $this->effectiveParams; }
    public function get_content_type() { return $this->contentType; }
    public function get_body_params() { return $this->bodyParams; }
    public function get_url_params() { return $this->urlParams; }
}
class FixtureRouteException extends RuntimeException {
    public function __construct($errorCode, $message, $status = 0) {
        parent::__construct($errorCode . ': ' . $message, $status);
    }
}
class WC_Cart {
    public $cart_context = '';
    public function __construct(private $items = [], private $total = 100) {}
    public function get_cart_contents() { return $this->items; }
    public function get_cart() { return $this->items; }
    public function get_total($context = 'view') { return $this->total; }
}
class HydrationCart extends WC_Cart {
    public $hydrated = false;
    public $getCartCalls = 0;
    public function __construct(private $fixtureItems, private $failHydration = false) {}
    public function get_cart_contents() { return $this->hydrated ? $this->fixtureItems : []; }
    public function get_cart() {
        $this->getCartCalls++;
        if ($this->failHydration) { throw new RuntimeException('synthetic hydration failure'); }
        if ($this->cart_context !== 'store-api') { throw new RuntimeException('missing Store API context'); }
        $this->hydrated = true;
        return $this->fixtureItems;
    }
}
class FixtureSession {
    public function __construct(private $hasSession = true, private $customerId = 'qa-session') {}
    public function has_session() { return $this->hasSession; }
    public function get_customer_id() { return $this->customerId; }
}
class FixtureProduct {
    public function __construct(private $sku) {}
    public function get_sku() { return $this->sku; }
}
class FixtureOrderItem {
    public function __construct(private $sku, private $quantity = 1) {}
    public function get_product() { return new FixtureProduct($this->sku); }
    public function get_quantity() { return $this->quantity; }
}
class FixtureOrder {
    public function __construct(
        private $method = 'woo-mercado-pago-basic',
        private $skus = ['QA-SYN-001'],
        private $total = 100,
        private $quantity = 1
    ) {}
    public function get_payment_method() { return $this->method; }
    public function get_items() {
        return array_map(fn($sku) => new FixtureOrderItem($sku, $this->quantity), $this->skus);
    }
    public function get_total($context = 'view') { return $this->total; }
    public function get_currency() { return 'COP'; }
}
class_alias(
    FixtureRouteException::class,
    'Automattic\\WooCommerce\\StoreApi\\Exceptions\\RouteException'
);

require __DIR__ . '/../infra/bqi-lightsail/mu-plugins/00-qa-cart-remove-batch.php';
require __DIR__ . '/../infra/bqi-lightsail/mu-plugins/qa-guard.php';

function check($condition, $message) {
    global $assertions;
    $assertions++;
    if (!$condition) {
        fwrite(STDERR, $message . PHP_EOL);
        exit(1);
    }
}
function is_guard_error($value, $code = 'qa_rest_write_disabled') {
    return $value instanceof WP_Error
        && $value->code === $code
        && ($value->data['status'] ?? null) === 403;
}
function make_batch_operation($path = '/wc/store/v1/cart/update-customer', $nonce = 'valid-nonce') {
    $body = $path === '/wc/store/v1/cart/remove-item'
        ? ['key' => 'synthetic-cart-key']
        : [
            'billing_address' => ['city' => 'Tunja QA'],
            'shipping_address' => ['city' => 'Tunja QA'],
        ];
    return [
        'method' => 'POST',
        'path' => $path,
        'data' => $body,
        'cache' => 'no-store',
        'body' => $body,
        'headers' => ['nonce' => $nonce],
    ];
}
function make_batch_request($operations = null, $options = []) {
    if ($operations === null) {
        $operations = [make_batch_operation()];
    }
    $payload = ['requests' => $operations];
    $raw = $options['raw'] ?? json_encode($payload, JSON_UNESCAPED_SLASHES);
    $json = json_decode($raw, true);
    $query = $options['query'] ?? ['_locale' => 'site'];
    $rawQuery = $options['rawQuery'] ?? ($query ? '_locale=site' : '');
    $effective = is_array($json) ? $json : [];
    foreach ($query as $key => $value) {
        $effective[$key] = $value;
    }
    if ($options['validation'] ?? true) {
        $effective['validation'] = 'normal';
    }
    return new Request(
        $options['method'] ?? 'POST',
        $options['route'] ?? '/wc/store/v1/batch',
        $raw,
        $query,
        ['QUERY_STRING' => $rawQuery],
        $json,
        $effective,
        $options['contentType'] ?? ['value' => 'application/json'],
        $options['bodyParams'] ?? [],
        $options['urlParams'] ?? []
    );
}

$sandboxApproved = getenv('BQI_QA_MP_SANDBOX_APPROVED') === '1'
    && getenv('BQI_QA_MP_SANDBOX_POLICY_ID') === 'bqi-mp-sandbox-v1';
check(
    bqi_qa_mp_sandbox_enabled() === true && $sandboxApproved,
    'Sandbox approval gate did not match the test mode.'
);
check(bqi_qa_mp_webhook_enabled(), 'Separate signed-webhook approval did not enable.');
putenv('BQI_QA_MP_WEBHOOK_SECRET=short');
check(!bqi_qa_mp_webhook_enabled(), 'Webhook gate accepted a short secret.');
putenv('BQI_QA_MP_WEBHOOK_SECRET=fixture-secret-for-offline-tests-only-0123456789');
putenv('BQI_QA_MP_WEBHOOK_POLICY_ID=wrong-policy');
check(!bqi_qa_mp_webhook_enabled(), 'Webhook gate accepted the wrong policy identifier.');
putenv('BQI_QA_MP_WEBHOOK_POLICY_ID=bqi-mp-webhook-v1');

// The provider egress allowlist is exact, test-token-bound, TLS verified and
// redirect-free. The SDK relies on WordPress's sslverify=true default.
$http = $hooks['pre_http_request'];
$sentinel = new stdClass();
$safeArgs = [
    'method' => 'GET',
    'headers' => ['Authorization' => 'Bearer ' . $fixtureTestToken],
    'redirection' => 0,
];
check($http($sentinel, $safeArgs, 'https://api.mercadopago.com/users/me') === $sentinel, 'Approved provider HTTPS was blocked.');
check(
    $http(
        $sentinel,
        array_merge($safeArgs, ['method' => 'POST']),
        'https://api.mercadopago.com/v1/asgard/preferences'
    ) === $sentinel,
    'Native Checkout Pro preference creation was blocked.'
);
foreach ([
    ['GET', 'https://api.mercadopago.com/merchant_orders/123456'],
    ['GET', 'https://api.mercadopago.com/v1/payments/123456'],
    ['GET', 'https://api.mercadopago.com/merchant_orders/search?preference_id=qa_pref_123'],
] as [$method, $url]) {
    check(
        $http($sentinel, array_merge($safeArgs, ['method' => $method]), $url) === $sentinel,
        "Reviewed read-only provider request was blocked: $url"
    );
}

// Native refunds are denied by default and require a short-lived, exact ID,
// amount, test-bearer, body, and header allowlist.
$refundPaymentId = '123456789998';
$refundUrl = 'https://api.mercadopago.com/ppcore/prod/transaction/v1/payments/'
    . $refundPaymentId . '/refund';
$refundBody = json_encode([
    'amount' => 25000,
    'metadata' => [
        'origin' => 'painel_woocommerce',
        'reason' => 'BQI QA sandbox refund test',
    ],
], JSON_THROW_ON_ERROR);
$refundArgs = [
    'method' => 'POST',
    'headers' => [
        'Authorization' => 'Bearer ' . $fixtureTestToken,
        'Content-Type' => 'application/json',
        'x-platform-id' => 'test-platform',
        'x-product-id' => 'test-product',
        'x-idempotency-key' => str_repeat('a', 64),
    ],
    'body' => $refundBody,
    'timeout' => 30,
    'redirection' => 0,
    'reject_unsafe_urls' => true,
    'user-agent' => 'platform:v1-whitelabel,type:mp_sdk',
    'data_format' => 'body',
    'blocking' => true,
    'cookies' => [],
    'stream' => false,
];
check(
    $http($sentinel, $refundArgs, $refundUrl) instanceof WP_Error,
    'Native refund egress was allowed by default'
);

$refundExpiresAt = (string) (time() + 3600);
putenv('BQI_QA_MP_REFUND_APPROVED=1');
putenv('BQI_QA_MP_REFUND_POLICY_ID=bqi-mp-refund-v1');
putenv('BQI_QA_MP_REFUND_PAYMENT_IDS=' . $refundPaymentId . ',123456789997');
putenv('BQI_QA_MP_REFUND_MAX_AMOUNT=100000');
putenv('BQI_QA_MP_REFUND_EXPIRES_AT=' . $refundExpiresAt);
check(
    $http($sentinel, $refundArgs, $refundUrl) === $sentinel,
    'Explicitly approved bounded native sandbox refund was blocked'
);
check(
    $http($sentinel, $refundArgs, $refundUrl) === $sentinel,
    'Byte-identical refund replay with the same provider idempotency key was blocked'
);
check(
    is_string(get_option('_bqi_qa_mp_refund_' . $refundPaymentId, false))
        && preg_match('/\A[a-f0-9]{64}\z/D', get_option('_bqi_qa_mp_refund_' . $refundPaymentId, '')) === 1
        && !str_contains(get_option('_bqi_qa_mp_refund_' . $refundPaymentId, ''), $fixtureTestToken)
        && !str_contains(get_option('_bqi_qa_mp_refund_' . $refundPaymentId, ''), $refundBody),
    'Refund reservation stores only a non-secret request digest'
);
$changedRefundKey = $refundArgs;
$changedRefundKey['headers']['x-idempotency-key'] = str_repeat('b', 64);
check(
    $http($sentinel, $changedRefundKey, $refundUrl) instanceof WP_Error,
    'A changed refund request was allowed for a reserved payment ID'
);
$secondRefundId = '123456789997';
$secondRefundUrl = 'https://api.mercadopago.com/ppcore/prod/transaction/v1/payments/'
    . $secondRefundId . '/refund';
check(
    $http($sentinel, $refundArgs, $secondRefundUrl) === $sentinel,
    'Second explicitly allowlisted payment ID was blocked'
);
$refundDenials = [
    [
        array_merge($refundArgs, ['body' => '{"amount":100001,"metadata":{"origin":"painel_woocommerce"}}']),
        $refundUrl,
        'over-cap refund amount',
    ],
    [
        array_merge($refundArgs, ['body' => '{"amount":1.5,"metadata":{"origin":"painel_woocommerce"}}']),
        $refundUrl,
        'fractional COP refund amount',
    ],
    [
        array_merge($refundArgs, ['body' => '{"amount":1,"amount":2,"metadata":{"origin":"painel_woocommerce"}}']),
        $refundUrl,
        'duplicate JSON amount',
    ],
    [
        array_merge($refundArgs, ['body' => '{"amount":1,"metadata":{"origin":"other"}}']),
        $refundUrl,
        'non-native refund origin',
    ],
    [
        array_merge($refundArgs, ['body' => '{"amount":1,"metadata":{"origin":"painel_woocommerce","reason":"customer data"}}']),
        $refundUrl,
        'unapproved free-text refund reason',
    ],
    [
        array_merge($refundArgs, ['headers' => array_merge($refundArgs['headers'], ['Content-Type' => 'text/plain'])]),
        $refundUrl,
        'non-JSON refund content type',
    ],
    [
        array_merge($refundArgs, ['headers' => array_merge($refundArgs['headers'], ['Authorization' => 'Bearer APP_USR-production-fixture-token'])]),
        $refundUrl,
        'production bearer token',
    ],
    [
        array_merge($refundArgs, ['body' => '{"amount":1,"metadata":{"origin":"painel_woocommerce"},"extra":true}']),
        $refundUrl,
        'extra refund body field',
    ],
    [
        $refundArgs,
        'https://api.mercadopago.com/ppcore/prod/transaction/v1/payments/123456789996/refund',
        'payment ID not explicitly allowlisted',
    ],
    [
        $refundArgs,
        $refundUrl . '?redirect=1',
        'refund query string',
    ],
    [
        array_merge($refundArgs, ['headers' => array_merge($refundArgs['headers'], ['X-Unreviewed' => 'value'])]),
        $refundUrl,
        'unreviewed refund header',
    ],
    [
        array_merge($refundArgs, ['headers' => array_merge($refundArgs['headers'], ['X-Idempotency-Key' => str_repeat('b', 64)])]),
        $refundUrl,
        'duplicate refund idempotency header',
    ],
    [
        array_merge($refundArgs, ['headers' => array_merge($refundArgs['headers'], ['authorization' => 'Bearer ' . $fixtureTestToken])]),
        $refundUrl,
        'duplicate refund authorization header',
    ],
    [
        array_merge($refundArgs, ['redirection' => 1]),
        $refundUrl,
        'refund redirect',
    ],
    [
        array_merge($refundArgs, ['sslverify' => false]),
        $refundUrl,
        'unverified refund TLS',
    ],
    [
        array_merge($refundArgs, ['timeout' => 120]),
        $refundUrl,
        'unbounded native timeout',
    ],
    [
        array_merge($refundArgs, ['reject_unsafe_urls' => false]),
        $refundUrl,
        'unsafe URL validation disabled',
    ],
    [
        array_merge($refundArgs, ['user-agent' => 'unreviewed']),
        $refundUrl,
        'unreviewed native client identity',
    ],
    [
        array_merge($refundArgs, ['cookies' => ['wordpress_logged_in' => 'fixture']]),
        $refundUrl,
        'cookies attached to provider refund',
    ],
    [
        array_merge($refundArgs, ['stream' => true]),
        $refundUrl,
        'streamed provider refund',
    ],
];
foreach ($refundDenials as [$args, $url, $description]) {
    check(
        $http($sentinel, $args, $url) instanceof WP_Error,
        'Unsafe native refund request was allowed: ' . $description
    );
}
putenv('BQI_QA_MP_REFUND_POLICY_ID=wrong-policy');
check(
    $http($sentinel, $refundArgs, $refundUrl) instanceof WP_Error,
    'Refund egress was allowed with an unrecognized policy ID'
);
putenv('BQI_QA_MP_REFUND_POLICY_ID=bqi-mp-refund-v1');
putenv('BQI_QA_MP_REFUND_PAYMENT_IDS=' . $refundPaymentId . ',' . $refundPaymentId);
check(
    $http($sentinel, $refundArgs, $refundUrl) instanceof WP_Error,
    'Refund egress was allowed with duplicate payment IDs'
);
putenv('BQI_QA_MP_REFUND_PAYMENT_IDS=' . $refundPaymentId . ',123456789997,123456789996');
check(
    $http($sentinel, $refundArgs, $refundUrl) instanceof WP_Error,
    'Refund egress was allowed with more than two payment IDs'
);
putenv('BQI_QA_MP_REFUND_PAYMENT_IDS=' . $refundPaymentId . ',123456789997');
putenv('BQI_QA_MP_REFUND_MAX_AMOUNT=300001');
check(
    $http($sentinel, $refundArgs, $refundUrl) instanceof WP_Error,
    'Refund policy accepted a per-request cap above the checkout ceiling'
);
putenv('BQI_QA_MP_REFUND_MAX_AMOUNT=100000');
putenv('BQI_QA_MP_REFUND_EXPIRES_AT=' . (string) (time() + 14401));
check(
    $http($sentinel, $refundArgs, $refundUrl) instanceof WP_Error,
    'Refund egress was allowed beyond the four-hour maximum window'
);
putenv('BQI_QA_MP_REFUND_EXPIRES_AT=' . (string) (time() - 1));
check(
    $http($sentinel, $refundArgs, $refundUrl) instanceof WP_Error,
    'Refund egress was allowed after policy expiry'
);
putenv('BQI_QA_MP_REFUND_APPROVED=0');
putenv('BQI_QA_MP_REFUND_EXPIRES_AT=' . $refundExpiresAt);
check(
    $http($sentinel, $refundArgs, $refundUrl) instanceof WP_Error,
    'Refund egress was allowed after refund approval was revoked'
);

foreach ([
    'http://api.mercadopago.com/users/me',
    'https://api.mercadopago.com.evil.invalid/users/me',
    'https://example.invalid/',
    'https://user@api.mercadopago.com/users/me',
    'https://api.mercadopago.com:444/users/me',
    'https://api.mercadopago.com/v1/asgard/preferences?redirect=1',
    'https://api.mercadopago.com/v1/payments/123/refunds',
    'https://api.mercadopago.com/v1/asgard/payments',
    'https://api.mercadopago.com/v1/payments/123?query=1',
] as $url) {
    $method = str_contains($url, '/v1/asgard/preferences') ? 'POST' : 'GET';
    check(
        $http($sentinel, array_merge($safeArgs, ['method' => $method]), $url) instanceof WP_Error,
        "Unexpected outbound URL allowance: $url"
    );
}
check(
    $http($sentinel, array_merge($safeArgs, ['redirection' => 1]), 'https://api.mercadopago.com/users/me') instanceof WP_Error,
    'Redirecting provider request was allowed.'
);
check(
    $http($sentinel, array_merge($safeArgs, ['sslverify' => false]), 'https://api.mercadopago.com/users/me') instanceof WP_Error,
    'Unverified provider TLS was allowed.'
);
check(
    $http($sentinel, array_merge($safeArgs, ['headers' => ['Authorization' => 'Bearer APP_USR-production-fixture-token']]), 'https://api.mercadopago.com/users/me') instanceof WP_Error,
    'Production authorization was allowed to egress.'
);
check(
    $http($sentinel, array_merge($safeArgs, ['headers' => []]), 'https://api.mercadopago.com/users/me') instanceof WP_Error,
    'Unauthenticated provider request was allowed.'
);
check(
    $http($sentinel, array_merge($safeArgs, [
        'headers' => [
            'Authorization' => 'Bearer ' . $fixtureTestToken,
            'authorization' => 'Bearer ' . $fixtureTestToken,
        ],
    ]), 'https://api.mercadopago.com/users/me') instanceof WP_Error,
    'Ambiguous duplicate authorization was allowed.'
);
putenv('BQI_QA_MP_SANDBOX_APPROVED=0');
check(
    $http($sentinel, $safeArgs, 'https://api.mercadopago.com/users/me') instanceof WP_Error,
    'Provider egress was allowed without explicit runtime approval.'
);
check(!bqi_qa_mp_webhook_enabled(), 'Webhook remained enabled after checkout approval was revoked.');
putenv('BQI_QA_MP_SANDBOX_APPROVED=1');
putenv('BQI_QA_MP_SANDBOX_POLICY_ID=wrong-policy');
check(
    $http($sentinel, $safeArgs, 'https://api.mercadopago.com/users/me') instanceof WP_Error,
    'Provider egress was allowed with an unrecognized policy ID.'
);
putenv('BQI_QA_MP_SANDBOX_POLICY_ID=bqi-mp-sandbox-v1');
check($hooks['pre_wp_mail']() === false, 'Mail guard missing.');

// The payment gate fails closed on environment, site, seller marker, app, and selected credential.
$savedEnvironment = $environment;
$savedOptions = $options;
$environment = 'production';
check(!bqi_qa_mp_sandbox_enabled(), 'Sandbox gate passed outside staging.');
$environment = 'staging';
$options['siteurl'] = 'https://example.invalid';
check(!bqi_qa_mp_sandbox_enabled(), 'Sandbox gate passed for another site.');
$options = $savedOptions;
$options['_test_user_v1'] = '0';
check(!bqi_qa_mp_sandbox_enabled(), 'Sandbox gate passed without the test-user marker.');
$options = $savedOptions;
$options['_mp_client_id'] = 'wrong-app';
check(!bqi_qa_mp_sandbox_enabled(), 'Sandbox gate passed for another app.');
$options = $savedOptions;
$options['checkbox_checkout_test_mode'] = 'no';
check(!bqi_qa_mp_sandbox_enabled(), 'Sandbox gate passed when test mode was disabled.');
$options = $savedOptions;
$options['_mp_access_token_test'] = 'APP_USR-production-fixture-token';
check(!bqi_qa_mp_sandbox_enabled(), 'Production credential collision passed as a test token.');
$options = $savedOptions;
$options['_mp_access_token_test'] = '';
check(!bqi_qa_mp_sandbox_enabled(), 'Sandbox gate passed without the test credential.');
$options = $savedOptions;
$options['_mp_access_token_prod'] = $fixtureTestToken;
check(!bqi_qa_mp_sandbox_enabled(), 'Production and sandbox credential collision was allowed.');
$options = $savedOptions;
putenv('BQI_QA_MP_SANDBOX_APPROVED=0');
check(!bqi_qa_mp_sandbox_enabled(), 'Sandbox gate passed without the runtime approval flag.');
check(!bqi_qa_mp_webhook_enabled(), 'Webhook gate passed without the runtime approval flag.');
putenv('BQI_QA_MP_SANDBOX_APPROVED=1');
putenv('BQI_QA_MP_SANDBOX_POLICY_ID=wrong-policy');
check(!bqi_qa_mp_sandbox_enabled(), 'Sandbox gate passed with the wrong policy identifier.');
putenv('BQI_QA_MP_SANDBOX_POLICY_ID=bqi-mp-sandbox-v1');
$environment = $savedEnvironment;

$gateways = [
    'woo-mercado-pago-basic' => (object) ['id' => 'woo-mercado-pago-basic'],
    'dropi' => (object) ['id' => 'dropi'],
];
$available = $hooks['woocommerce_available_payment_gateways']($gateways);
check(
    $sandboxApproved
        ? array_keys($available) === ['woo-mercado-pago-basic']
        : $available === [],
    'Payment gateway allowlist did not match sandbox approval.'
);
if ($sandboxApproved) {
    $environment = 'production';
    check(
        $hooks['woocommerce_available_payment_gateways']($gateways) === [],
        'Payment gateway permission activated outside staging.'
    );
    $environment = 'staging';
}

$checkoutData = ['payment_method' => 'woo-mercado-pago-basic'];
$checkoutErrors = new CheckoutErrors();
if ($sandboxApproved) {
    $woo = (object) [
        'cart' => new WC_Cart([
            'synthetic-cart-key' => [
                'data' => new FixtureProduct('QA-SYN-001'),
                'quantity' => 1,
            ],
        ]),
    ];
    $hooks['woocommerce_after_checkout_validation']($checkoutData, $checkoutErrors);
    check($checkoutErrors->codes === [], 'Approved synthetic Mercado Pago checkout was blocked.');

    foreach ([
        [['payment_method' => 'dropi'], $woo, 'COP', 'other gateway'],
        [$checkoutData, (object) ['cart' => new WC_Cart([
            'real-cart-key' => [
                'data' => new FixtureProduct('REAL-SKU'),
                'quantity' => 1,
            ],
        ])], 'COP', 'non-synthetic product'],
        [$checkoutData, (object) ['cart' => new WC_Cart([])], 'COP', 'empty cart'],
        [$checkoutData, $woo, 'USD', 'wrong currency'],
        [$checkoutData, (object) ['cart' => new WC_Cart([
            'synthetic-cart-key' => [
                'data' => new FixtureProduct('QA-SYN-001'),
                'quantity' => 4,
            ],
        ])], 'COP', 'quantity above policy limit'],
        [$checkoutData, (object) ['cart' => new WC_Cart([
            'synthetic-cart-key' => [
                'data' => new FixtureProduct('QA-SYN-001'),
                'quantity' => 1.5,
            ],
        ])], 'COP', 'fractional quantity'],
        [$checkoutData, (object) ['cart' => new WC_Cart([
            'synthetic-cart-key' => [
                'data' => new FixtureProduct('QA-SYN-001'),
                'quantity' => 1,
            ],
        ], 300001)], 'COP', 'order total above policy limit'],
    ] as [$invalidData, $invalidWoo, $invalidCurrency, $label]) {
        $woo = $invalidWoo;
        $currency = $invalidCurrency;
        $errors = new CheckoutErrors();
        $hooks['woocommerce_after_checkout_validation']($invalidData, $errors);
        check($errors->codes === ['qa_no_checkout'], "Checkout guard allowed $label.");
    }

    $woo = (object) [
        'cart' => new WC_Cart([
            'synthetic-cart-key' => [
                'data' => new FixtureProduct('QA-SYN-001'),
                'quantity' => 1,
            ],
        ]),
    ];
    $currency = 'COP';
    $environment = 'production';
    $errors = new CheckoutErrors();
    $hooks['woocommerce_after_checkout_validation']($checkoutData, $errors);
    check($errors->codes === ['qa_no_checkout'], 'Production checkout permission activated.');
    $environment = 'staging';
} else {
    $hooks['woocommerce_after_checkout_validation']($checkoutData, $checkoutErrors);
    check($checkoutErrors->codes === ['qa_no_checkout'], 'Checkout passed without explicit sandbox approval.');
}
$woo = null;
$currency = 'COP';
check($hooks['pre_option_blog_public']() === '0', 'Noindex guard missing.');
$checkoutOutput = '';
ob_start();
$hooks['wp_body_open']();
$checkoutOutput = ob_get_clean();
check(str_contains($checkoutOutput, 'QA — datos sintéticos, sin pagos ni pedidos reales.'), 'QA banner missing.');

$orderHook = $hooks['woocommerce_store_api_checkout_order_processed'];
if ($sandboxApproved) {
    $orderHook(new FixtureOrder());
    $rejectedOrder = false;
    try {
        $orderHook(new FixtureOrder('woo-mercado-pago-basic', ['REAL-SKU'], 100));
    } catch (FixtureRouteException $error) {
        $rejectedOrder = $error->getCode() === 403;
    }
    check($rejectedOrder, 'Non-synthetic sandbox order was not rejected.');

    foreach ([
        [new FixtureOrder('woo-mercado-pago-basic', ['QA-SYN-001'], 300001), 'total over policy limit'],
        [new FixtureOrder('woo-mercado-pago-basic', ['QA-SYN-001'], 100, 4), 'quantity over policy limit'],
        [new FixtureOrder('woo-mercado-pago-basic', ['QA-SYN-001'], 100, 1.5), 'fractional order quantity'],
    ] as [$invalidOrder, $label]) {
        $invalidOrderRejected = false;
        try {
            $orderHook($invalidOrder);
        } catch (FixtureRouteException $error) {
            $invalidOrderRejected = $error->getCode() === 403;
        }
        check($invalidOrderRejected, "Order hook allowed $label.");
    }

    $environment = 'production';
    $productionOrderRejected = false;
    try {
        $orderHook(new FixtureOrder());
    } catch (FixtureRouteException $error) {
        $productionOrderRejected = $error->getCode() === 403;
    }
    check($productionOrderRejected, 'Synthetic order permission activated outside staging.');
    $environment = 'staging';
} else {
    $rejectedOrder = false;
    try {
        $orderHook(new FixtureOrder());
    } catch (FixtureRouteException $error) {
        $rejectedOrder = $error->getCode() === 403;
    }
    check($rejectedOrder, 'Order passed without explicit sandbox approval.');
}

$rest = $hooks['rest_pre_dispatch'];
$methods = ['GET', 'HEAD', 'OPTIONS', 'POST', 'PUT', 'PATCH', 'DELETE'];
$routes = [
    '/wc/store/v1/cart/update-item',
    '/wc/store/v1/cart/remove-item',
    '/wc/store/v1/cart/add-item',
    '/wc/store/v1/cart/update-customer',
    '/wc/store/v1/cart/apply-coupon',
    '/wc/store/v1/cart/select-shipping-rate',
    '/wc/store/v1/checkout',
    '/wc/store/v1/checkout/123',
    '/wc/store/v1/batch',
    '/batch/v1',
    '/wc/v3/orders',
    '/wc/v3/products',
    '/wp/v2/users',
    '/wp/v2/settings',
    '/wc/store/v2/cart/update-item',
    '/wc/store/v1/cart/update-item/extra',
    '/wc/store/v1/cart/update-item/',
    '/wc/store/v1/cart/UPDATE-ITEM',
    '/bakata/v1/mercadopago/payment',
];
$count = 0;
foreach (['staging', 'production', 'development', 'local'] as $env) {
    $environment = $env;
    foreach ($methods as $method) {
        foreach ($routes as $route) {
            $request = new Request($method, $route);
            $writeAllowed = $env === 'staging'
                && $sandboxApproved
                && in_array($method, ['POST', 'PUT', 'PATCH'], true)
                && in_array($route, [
                    '/wc/store/v1/cart/add-item',
                    '/wc/store/v1/cart/update-customer',
                    '/wc/store/v1/cart/select-shipping-rate',
                    '/wc/store/v1/checkout',
                ], true)
                && ($method === 'POST' || $route === '/wc/store/v1/checkout');
            $cartAllowed = $env === 'staging'
                && $method === 'POST'
                && in_array($route, [
                    '/wc/store/v1/cart/update-item',
                    '/wc/store/v1/cart/remove-item',
                ], true);
            $webhookAllowed = $env === 'staging'
                && $method === 'POST'
                && $sandboxApproved
                && $route === '/bakata/v1/mercadopago/payment'
                && bqi_qa_mp_webhook_enabled();
            $expected = in_array($method, ['GET', 'HEAD', 'OPTIONS'], true)
                || $writeAllowed
                || $cartAllowed
                || $webhookAllowed;
            $result = $rest($sentinel, null, $request);
            check(
                $expected
                    ? $result === $sentinel
                    : is_guard_error($result),
                "Unexpected REST decision: $env $method $route"
            );
            $count++;
        }
    }
}

$policyId = getenv('BQI_QA_MP_SANDBOX_POLICY_ID');
putenv('BQI_QA_MP_SANDBOX_APPROVED=0');
check(
    $hooks['woocommerce_available_payment_gateways']($gateways) === [],
    'Payment gateways remained available without explicit sandbox approval.'
);
$disabledCheckout = new CheckoutErrors();
$hooks['woocommerce_after_checkout_validation'](
    ['payment_method' => 'woo-mercado-pago-basic'],
    $disabledCheckout
);
check($disabledCheckout->codes === ['qa_no_checkout'], 'Checkout passed without runtime sandbox approval.');
check(
    is_guard_error($rest($sentinel, null, new Request('POST', '/wc/store/v1/cart/add-item'))),
    'REST cart write passed without runtime sandbox approval.'
);
$disabledOrderRejected = false;
try {
    $hooks['woocommerce_store_api_checkout_order_processed'](new FixtureOrder());
} catch (FixtureRouteException $error) {
    $disabledOrderRejected = $error->getCode() === 403;
}
check($disabledOrderRejected, 'Synthetic order passed without runtime sandbox approval.');
putenv('BQI_QA_MP_SANDBOX_APPROVED=1');
putenv('BQI_QA_MP_SANDBOX_POLICY_ID=' . $policyId);

$environment = 'staging';
$validUpdate = make_batch_request([make_batch_operation()]);
$parsedUpdate = bqi_qa_cart_batch_operation($validUpdate);
check(
    is_array($parsedUpdate)
        && $parsedUpdate['path'] === '/wc/store/v1/cart/update-customer'
        && $parsedUpdate['nonce'] === 'valid-nonce',
    'Exact update-customer batch was not recognized.'
);

$batchCases = [
    [make_batch_request([make_batch_operation('/wc/store/v1/cart/apply-coupon')]), false, 'other inner route'],
    [make_batch_request([make_batch_operation('/wc/store/v1/cart/update-customer?x=1')]), false, 'inner query'],
    [make_batch_request([make_batch_operation('/wc/store/v1/cart/update-customer', 'invalid')]), true, 'non-empty nonce field'],
    [make_batch_request([make_batch_operation(), make_batch_operation()]), false, 'multiple inner requests'],
    [make_batch_request([make_batch_operation()], ['method' => 'PUT']), false, 'outer method'],
    [make_batch_request([make_batch_operation()], ['route' => '/wc/v3/batch']), false, 'outer route'],
    [make_batch_request([make_batch_operation()], ['contentType' => ['value' => 'text/plain']]), false, 'content type'],
    [make_batch_request([make_batch_operation()], ['rawQuery' => '_locale=site&extra=1']), false, 'extra query'],
    [make_batch_request([make_batch_operation()], ['query' => ['_locale' => 'site', 'extra' => '1'], 'rawQuery' => '_locale=site&extra=1']), false, 'parsed extra query'],
    [make_batch_request([make_batch_operation()], ['bodyParams' => ['extra' => '1']]), false, 'form body'],
    [make_batch_request([make_batch_operation()], ['urlParams' => ['id' => 1]]), false, 'url parameters'],
];
foreach ($batchCases as [$request, $expected, $label]) {
    check(
        (bool) bqi_qa_cart_batch_operation($request) === $expected,
        "Batch parser unexpectedly accepted/rejected $label."
    );
}

// Preserve #151's exact remove shape and raw query negatives.
$removeOp = make_batch_operation('/wc/store/v1/cart/remove-item');
foreach ([
    ['key' => 'synthetic-cart-key', 'extra' => true],
    ['key' => 10],
    ['key' => ''],
] as $badBody) {
    $op = $removeOp;
    $op['body'] = $op['data'] = $badBody;
    check(!bqi_qa_cart_batch_operation(make_batch_request([$op])), 'Invalid remove body accepted.');
}
$objectPayload = json_encode(['requests' => (object) ['0' => $removeOp]]);
check(!bqi_qa_cart_batch_operation(make_batch_request([], ['raw' => $objectPayload])), 'Object instead of requests array accepted.');
foreach (['_locale=site&', '_locale=site;extra=x', '%5Flocale=site', '_locale=site%26extra%3Dx', '_locale=site&_locale=site'] as $badQuery) {
    check(!bqi_qa_cart_batch_operation(make_batch_request([$removeOp], ['rawQuery' => $badQuery])), 'Ambiguous raw locale accepted.');
}
$op = $removeOp;
$op['headers'] = ['nOnCe' => 'valid-nonce'];
unset($op['cache']);
check(is_array(bqi_qa_cart_batch_operation(make_batch_request([$op]))), 'Original native nonce/cache shape rejected.');
foreach ([['Nonce' => 'valid-nonce', 'nonce' => 'valid-nonce'], ['nonce' => ['bad']], ['nonce' => ''], ['nonce' => 'valid-nonce', 'X-Extra' => 'extra']] as $badHeaders) {
    $op = $removeOp;
    $op['headers'] = $badHeaders;
    check(!bqi_qa_cart_batch_operation(make_batch_request([$op])), 'Ambiguous nonce header accepted.');
}
$duplicateRaw = '{"requests":[{"method":"POST","method":"DELETE","path":"/wc/store/v1/cart/update-customer","data":{},"body":{},"headers":{"nonce":"valid-nonce"}}]}';
$duplicateRequest = make_batch_request([], ['raw' => $duplicateRaw]);
check(bqi_qa_json_has_duplicate_object_keys($duplicateRaw), 'Duplicate JSON key was not detected.');
check(!bqi_qa_cart_batch_operation($duplicateRequest), 'Duplicate JSON key batch was allowed.');
$malformedRequest = make_batch_request([], ['raw' => '{broken']);
check(!bqi_qa_cart_batch_operation($malformedRequest), 'Malformed JSON batch was allowed.');

$batchResult = $rest($sentinel, null, $validUpdate);
check(
    $sandboxApproved
        ? $batchResult === $sentinel
        : is_guard_error($batchResult),
    'Update-customer batch decision ignored the explicit sandbox gate.'
);
$invalidBatchResult = $rest($sentinel, null, make_batch_request([make_batch_operation('/wc/store/v1/cart/apply-coupon')]));
check(is_guard_error($invalidBatchResult), 'Non-allowlisted batch operation was allowed.');
$invalidOuterNonceResult = $rest(
    $sentinel,
    null,
    make_batch_request([make_batch_operation('/wc/store/v1/cart/update-customer', 'invalid')])
);
check(is_guard_error($invalidOuterNonceResult), 'Invalid nested nonce passed the outer batch guard.');
if ($sandboxApproved) {
    $environment = 'production';
    check(
        is_guard_error($rest($sentinel, null, $validUpdate)),
        'Special batch operation was allowed outside staging.'
    );
    $environment = 'staging';
}

$beforeCallbacks = $hooks['rest_request_before_callbacks'];
$callbackResponse = new stdClass();
if ($sandboxApproved) {
    $beforeUpdate = $beforeCallbacks($callbackResponse, null, $validUpdate);
    check($beforeUpdate === $callbackResponse, 'Native update-customer batch was intercepted.');
    $invalidNonceResponse = $beforeCallbacks(
        $callbackResponse,
        null,
        make_batch_request([make_batch_operation('/wc/store/v1/cart/update-customer', 'invalid')])
    );
    check(is_guard_error($invalidNonceResponse), 'Invalid nested nonce was not rejected.');

    $woo = (object) [
        'cart' => new WC_Cart([
            'synthetic-cart-key' => ['product_id' => 10],
        ]),
        'session' => new FixtureSession(),
    ];
    $removeRequest = make_batch_request([
        make_batch_operation('/wc/store/v1/cart/remove-item'),
    ]);
    check(
        $beforeCallbacks($callbackResponse, null, $removeRequest) === $callbackResponse,
        'Native synthetic cart removal batch was not allowed.'
    );
    // A genuinely unhydrated fixture detects removal of get_cart() or context setup.
    $fixtureLoadMode = 'valid';
    $action_count['woocommerce_load_cart_from_session'] = 0;
    $woo = null;
    $nonceChecks = [];
    check($beforeCallbacks($callbackResponse, null, $removeRequest) === $callbackResponse, 'Lazy cart initialization failed.');
    check($action_count['woocommerce_load_cart_from_session'] === 1 && $woo->cart->hydrated && $woo->cart->getCartCalls === 1, 'Cart was not initialized and hydrated exactly once.');
    check($nonceChecks === [['loaded' => false, 'hydrated' => false], ['loaded' => true, 'hydrated' => true]], 'Nonce was not checked before and after hydration.');
    foreach (['foreign', 'wrong-product', 'no-session', 'throw', 'hydrate-throw'] as $fixtureLoadMode) {
        $action_count['woocommerce_load_cart_from_session'] = 0;
        $woo = null;
        check(is_guard_error($beforeCallbacks($callbackResponse, null, $removeRequest)), 'Unsafe lazy cart fixture accepted: ' . $fixtureLoadMode);
    }
    $fixtureLoadMode = 'valid';
    $action_count['woocommerce_load_cart_from_session'] = 0;
    $woo = null;
    $nonceChecks = [];
    $badNonce = make_batch_request([make_batch_operation('/wc/store/v1/cart/remove-item', 'invalid')]);
    check(is_guard_error($beforeCallbacks($callbackResponse, null, $badNonce)) && $action_count['woocommerce_load_cart_from_session'] === 0, 'Invalid nonce initialized the cart.');
    $fixtureLoadMode = 'none';
    $action_count['woocommerce_load_cart_from_session'] = 1;
    $woo = (object) ['cart' => new WC_Cart(), 'session' => new FixtureSession()];
    $woo->cart = new WC_Cart([
        'synthetic-cart-key' => ['product_id' => 999],
    ]);
    check(
        is_guard_error($beforeCallbacks($callbackResponse, null, $removeRequest)),
        'Non-synthetic cart removal was allowed.'
    );
} else {
    check(
        $beforeCallbacks($callbackResponse, null, $validUpdate) === $callbackResponse,
        'Sandbox-disabled callback changed a native response.'
    );
}

$environment = $savedEnvironment;
$options = $savedOptions;
echo 'PASS: ' . $assertions . ' route, batch, environment, payment, egress and safety contracts; sandbox approval='
    . ($sandboxApproved ? 'enabled' : 'disabled') . PHP_EOL;

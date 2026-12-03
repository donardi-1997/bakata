<?php
// Offline contract tests for the real MU plugin; no WordPress or AWS calls.
define('ABSPATH', __DIR__);
$hooks = [];
$environment = 'staging';
$woo = (object) [];
$wcLoaded = false;
$wcLoadMode = 'valid';
$nonceChecks = [];
function add_filter($hook, $callback, $priority = 10, $args = 1) { global $hooks; $hooks[$hook] = $callback; }
function add_action($hook, $callback, $priority = 10, $args = 1) { add_filter($hook, $callback, $priority, $args); }
function wp_get_environment_type() { global $environment; return $environment; }
function __return_false() { return false; }
function is_wp_error($value) { return $value instanceof WP_Error; }
function wp_verify_nonce($nonce, $action) {
    global $nonceChecks, $wcLoaded, $woo;
    $hydrated = isset($woo->cart) && $woo->cart instanceof Cart && $woo->cart->hydrated;
    $nonceChecks[] = ['sessionInitialized' => $wcLoaded, 'cartHydrated' => $hydrated];
    return $action === 'wc_store_api' && $nonce === 'valid-nonce';
}
function did_action($action) { global $wcLoaded; return $action === 'woocommerce_load_cart_from_session' && $wcLoaded ? 1 : 0; }
function wc_load_cart() {
    global $woo, $wcLoaded, $wcLoadMode;
    if ($wcLoadMode === 'foreign') {
        $woo = (object) ['cart' => new Cart(['other-session-key' => ['product_id' => 10]]), 'session' => new Session('guest-a', true)];
    } elseif ($wcLoadMode === 'wrong-product') {
        $woo = (object) ['cart' => new Cart(['synthetic-cart-key' => ['product_id' => 99]]), 'session' => new Session('guest-a', true)];
    } elseif ($wcLoadMode === 'no-session') {
        $woo = (object) ['cart' => new Cart(['synthetic-cart-key' => ['product_id' => 10]]), 'session' => new Session('', false)];
    } else {
        $woo = (object) ['cart' => new Cart(['synthetic-cart-key' => ['product_id' => 10]]), 'session' => new Session('guest-a', true)];
    }
    $wcLoaded = true;
}
function WC() { global $woo; return $woo; }
class WP_Error {
    public function __construct(public $code, public $message, public $data = []) {}
}
class Request {
    public function __construct(
        private $method,
        private $route,
        private $body = null,
        private $rawBody = null,
        private $contentType = ['value' => 'application/json'],
        private $query = [],
        private $form = [],
        private $url = [],
        private $effective = null,
        private $server = ['QUERY_STRING' => '']
    ) {}
    public function get_method() { return $this->method; }
    public function get_route() { return $this->route; }
    public function get_json_params() { return $this->body; }
    public function get_params() { return $this->effective ?? $this->body; }
    public function get_body() { return $this->rawBody ?? json_encode($this->body); }
    public function get_content_type() { return $this->contentType; }
    public function get_query_params() { return $this->query; }
    public function get_body_params() { return $this->form; }
    public function get_url_params() { return $this->url; }
    public function get_server_params() { return $this->server; }
}
class WC_Cart {}
class Cart extends WC_Cart {
    public $hydrated = false;
    public $cart_context = null;
    public $getCartCalls = 0;
    public function __construct(private $items) {}
    public function get_cart() { $this->getCartCalls++; $this->hydrated = true; return $this->items; }
    public function get_cart_contents() { return $this->hydrated ? $this->items : []; }
}
class Session {
    public function __construct(private $customerId, private $active) {}
    public function has_session() { return $this->active; }
    public function get_customer_id() { return $this->customerId; }
}
class CheckoutErrors {
    public $codes = [];
    public function add($code, $message) { $this->codes[] = $code; }
}
require __DIR__ . '/../infra/bqi-lightsail/mu-plugins/qa-guard.php';
function check($condition, $message) {
    if (!$condition) { fwrite(STDERR, $message . PHP_EOL); exit(1); }
}
$filter = $hooks['rest_pre_dispatch'];
$sentinel = new stdClass();
$allowed = ['/wc/store/v1/cart/update-item', '/wc/store/v1/cart/remove-item'];
$count = 0;
foreach (['staging','production','development','local'] as $environment) {
    foreach (['GET','HEAD','OPTIONS','POST','PUT','PATCH','DELETE'] as $method) {
        foreach (array_merge($allowed, [
            '/wc/store/v1/cart/add-item', '/wc/store/v1/cart/update-customer',
            '/wc/store/v1/cart/apply-coupon', '/wc/store/v1/checkout',
            '/wc/store/v1/checkout/123', '/wc/store/v1/batch', '/batch/v1',
            '/wc/v3/orders', '/wc/v3/products', '/wp/v2/users',
            '/wp/v2/settings', '/wc/store/v2/cart/update-item',
            '/wc/store/v1/cart/update-item/extra', '/wc/store/v1/cart/update-item/',
            '/wc/store/v1/cart/UPDATE-ITEM'
        ]) as $route) {
            $pass = in_array($method, ['GET','HEAD','OPTIONS'], true)
                || ($environment === 'staging' && $method === 'POST' && in_array($route, $allowed, true));
            $result = $filter($sentinel, null, new Request($method, $route));
            check($pass ? $result === $sentinel : ($result instanceof WP_Error
                && $result->code === 'qa_rest_write_disabled' && $result->data['status'] === 403),
                "Unexpected decision: $environment $method $route");
            $count++;
        }
    }
}
$validOperation = [
    'method' => 'POST',
    'path' => '/wc/store/v1/cart/remove-item',
    'data' => ['key' => 'synthetic-cart-key'],
    'cache' => 'no-store',
    'body' => ['key' => 'synthetic-cart-key'],
    'headers' => ['Nonce' => 'valid-nonce'],
];
$batch = ['requests' => [$validOperation]];
$batchCases = [
    [$batch, true, 'captured synthetic remove'],
    [array_merge($batch, ['requests' => [array_merge($validOperation, ['headers' => ['nOnCe' => 'valid-nonce']])]]), true, 'case-insensitive native Nonce header'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/cart/remove-item',
        'data' => ['key' => 'synthetic-cart-key'], 'body' => ['key' => 'synthetic-cart-key'],
        'headers' => ['nonce' => 'valid-nonce'],
    ]]]), true, 'confirmed data/body shape without optional cache'],
    [array_merge($batch, ['requests' => [
        array_merge($validOperation, ['data' => ['key' => 'different-private-key']]),
    ]]), false, 'data/body key mismatch'],
    [array_merge($batch, ['requests' => [
        array_merge($validOperation, ['data' => ['key' => 'synthetic-cart-key', 'extra' => true]]),
    ]]), false, 'extra data field'],
    [array_merge($batch, ['requests' => [array_merge($validOperation, ['cache' => 'default'])]]), false, 'unsupported cache policy'],
    [array_merge($batch, ['requests' => [array_merge($validOperation, ['cache' => false])]]), false, 'non-string cache policy'],
    [array_merge($batch, ['requests' => [array_merge($validOperation, ['unexpected' => true])]]), false, 'unexpected operation field'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/cart/update-item',
        'body' => ['key' => 'synthetic-cart-key', 'quantity' => 2], 'headers' => ['nonce' => 'valid-nonce'],
    ]]]), false, 'update-item excluded from observed exception'],
    [array_merge($batch, ['requests' => array_merge($batch['requests'], $batch['requests'])]), false, 'multi-op batch'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/checkout',
        'body' => ['key' => 'synthetic-cart-key'], 'headers' => ['nonce' => 'valid-nonce'],
    ]]]), false, 'checkout batch'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/cart/remove-item',
        'body' => ['key' => 'synthetic-cart-key', 'extra' => true], 'headers' => ['nonce' => 'valid-nonce'],
    ]]]), false, 'unexpected body field'],
    [array_merge($batch, ['requests' => (object) ['0' => $validOperation]]), false, 'object instead of JSON array'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/cart/remove-item',
        'body' => ['key' => 10], 'headers' => ['nonce' => 'valid-nonce'],
    ]]]), false, 'non-string cart key'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/cart/remove-item',
        'data' => ['key' => 'synthetic-cart-key'], 'body' => ['key' => 'synthetic-cart-key'], 'headers' => ['nOnCe' => ['not-scalar']],
    ]]]), false, 'non-scalar case-insensitive nonce header'],
    [array_merge($batch, ['requests' => [array_merge($validOperation, ['headers' => ['Nonce' => 'valid-nonce', 'nonce' => 'valid-nonce']])]]), false, 'duplicate nonce header names'],
    [array_merge($batch, ['requests' => [array_merge($validOperation, ['headers' => ['Nonce' => 'valid-nonce', 'X-Extra' => 'extra']])]]), false, 'additional inner header'],
    [array_merge($batch, ['requests' => [array_merge($validOperation, ['headers' => ['NONCE' => '']])]]), false, 'empty case-insensitive nonce header'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/cart/remove-item',
        'body' => ['key' => 'synthetic-cart-key'], 'headers' => ['nonce' => ['not-scalar']],
    ]]]), false, 'array nonce'],
    [array_merge($batch, ['unexpected' => true]), false, 'unexpected root field'],
    [array_merge($batch, ['validation' => null]), false, 'validation root field not observed'],
];
foreach ($batchCases as [$payload, $should_pass, $label]) {
    $request = new Request('POST', '/wc/store/v1/batch', $payload);
    check(is_array(bqi_qa_cart_remove_batch_operation($request)) === $should_pass, "Unexpected observed-shape result: $label");
    $result = $filter($sentinel, null, $request);
    check($result instanceof WP_Error && $result->code === 'qa_rest_write_disabled', "Batch candidate must be off by default: $label");
}
check(!bqi_qa_batch_candidate_enabled(), 'Batch candidate must be disabled without explicit config');
$malformed = new Request('POST', '/wc/store/v1/batch', $batch, '{"requests":');
check(bqi_qa_cart_remove_batch_operation($malformed) === false, 'Malformed raw JSON must fail closed');
$duplicateJson = new Request('POST', '/wc/store/v1/batch', $batch, '{"requests":[],"requests":[]}');
check(bqi_qa_cart_remove_batch_operation($duplicateJson) === false, 'Duplicate JSON object keys must fail closed');
$queryRequest = new Request('POST', '/wc/store/v1/batch', $batch, null, ['value' => 'application/json'], ['unexpected' => 'x']);
check(bqi_qa_cart_remove_batch_operation($queryRequest) === false, 'Unexpected query parameter must fail closed');
$localeRequest = new Request(
    'POST', '/wc/store/v1/batch', $batch, null, ['value' => 'application/json'],
    ['_locale' => 'site'], [], [], ['requests' => $batch['requests'], '_locale' => 'site'],
    ['QUERY_STRING' => '_locale=site']
);
check(is_array(bqi_qa_cart_remove_batch_operation($localeRequest)), 'Exact _locale=site query must be allowed');
foreach (['_locale=site&', '_locale=site;extra=x', '%5Flocale=site', '_locale=site%26extra%3Dx'] as $rawLocaleQuery) {
    $unauthorizedLocaleRepresentation = new Request(
        'POST', '/wc/store/v1/batch', $batch, null, ['value' => 'application/json'],
        ['_locale' => 'site'], [], [], ['requests' => $batch['requests'], '_locale' => 'site'],
        ['QUERY_STRING' => $rawLocaleQuery]
    );
    check(
        bqi_qa_cart_remove_batch_operation($unauthorizedLocaleRepresentation) === false,
        "Unauthorized raw query representation accepted: $rawLocaleQuery"
    );
}
$effectiveValidation = new Request(
    'POST', '/wc/store/v1/batch', $batch, null, ['value' => 'application/json'],
    [], [], [], ['requests' => $batch['requests'], 'validation' => 'normal']
);
check(is_array(bqi_qa_cart_remove_batch_operation($effectiveValidation)), 'Known normal effective validation parameter must remain aligned');
$localeEffectiveMismatch = new Request(
    'POST', '/wc/store/v1/batch', $batch, null, ['value' => 'application/json'],
    ['_locale' => 'site'], [], [], ['requests' => [], '_locale' => 'site'],
    ['QUERY_STRING' => '_locale=site']
);
check(bqi_qa_cart_remove_batch_operation($localeEffectiveMismatch) === false, 'Mismatched effective params must fail closed');
$localeDuplicate = new Request(
    'POST', '/wc/store/v1/batch', $batch, null, ['value' => 'application/json'],
    ['_locale' => 'site'], [], [], ['requests' => $batch['requests'], '_locale' => 'site'],
    ['QUERY_STRING' => '_locale=site&_locale=site']
);
check(bqi_qa_cart_remove_batch_operation($localeDuplicate) === false, 'Duplicate raw locale query must fail closed');
$localeWrongValue = new Request(
    'POST', '/wc/store/v1/batch', $batch, null, ['value' => 'application/json'],
    ['_locale' => 'user'], [], [], ['requests' => $batch['requests'], '_locale' => 'user'],
    ['QUERY_STRING' => '_locale=user']
);
check(bqi_qa_cart_remove_batch_operation($localeWrongValue) === false, 'Wrong locale value must fail closed');
$localeArray = new Request(
    'POST', '/wc/store/v1/batch', $batch, null, ['value' => 'application/json'],
    ['_locale' => ['site']], [], [], ['requests' => $batch['requests'], '_locale' => ['site']],
    ['QUERY_STRING' => '_locale%5B%5D=site']
);
check(bqi_qa_cart_remove_batch_operation($localeArray) === false, 'Array locale query must fail closed');
$localeExtra = new Request(
    'POST', '/wc/store/v1/batch', $batch, null, ['value' => 'application/json'],
    ['_locale' => 'site', 'extra' => 'sensitive'], [], [],
    ['requests' => $batch['requests'], '_locale' => 'site', 'extra' => 'sensitive'],
    ['QUERY_STRING' => '_locale=site&extra=sensitive']
);
check(bqi_qa_cart_remove_batch_operation($localeExtra) === false, 'Additional query parameter must fail closed');
$formRequest = new Request('POST', '/wc/store/v1/batch', $batch, null, ['value' => 'application/json'], [], ['unexpected' => 'x']);
check(bqi_qa_cart_remove_batch_operation($formRequest) === false, 'Unexpected form parameter must fail closed');
$effectiveRequest = new Request('POST', '/wc/store/v1/batch', $batch, null, ['value' => 'application/json'], [], [], [], ['requests' => $batch['requests'], 'unexpected' => 'x']);
check(bqi_qa_cart_remove_batch_operation($effectiveRequest) === false, 'Unexpected effective parameter must fail closed');
$contentTypeRequest = new Request('POST', '/wc/store/v1/batch', $batch, null, ['value' => 'text/plain']);
check(bqi_qa_cart_remove_batch_operation($contentTypeRequest) === false, 'Wrong content type must fail closed');
$wrongRoute = new Request('POST', '/wc/store/v1/batch/extra', $batch);
check(bqi_qa_cart_remove_batch_operation($wrongRoute) === false, 'Nested batch route must fail closed');

// Offline-only opt-in exercises the dormant candidate boundary. Real installs
// have no such constant unless separately approved for QA deployment.
define('BQI_QA_ENABLE_CART_REMOVE_BATCH', true);
$environment = 'staging';
$validRequest = new Request(
    'POST', '/wc/store/v1/batch', $batch, null, ['value' => 'application/json'],
    ['_locale' => 'site'], [], [], ['requests' => $batch['requests'], '_locale' => 'site'],
    ['QUERY_STRING' => '_locale=site']
);
$wcLoadMode = 'valid';
$wcLoaded = false;
$nonceChecks = [];
check($filter($sentinel, null, $validRequest) === $sentinel, 'Enabled exact candidate should reach pre-callback validation only');
$beforeCallbacks = $hooks['rest_request_before_callbacks'];
check($beforeCallbacks(null, [], $validRequest) === null, 'Valid initialized session/cart candidate should pass pre-callback guard');
check($wcLoaded, 'wc_load_cart() should initialize Woo state before ownership validation');
check(WC()->cart->hydrated && WC()->cart->getCartCalls === 1, 'CartController-equivalent get_cart() must hydrate after wc_load_cart()');
check(WC()->cart->cart_context === 'store-api', 'Candidate must set the Store API cart context before hydration');
check(count($nonceChecks) === 2
    && $nonceChecks[0] === ['sessionInitialized' => false, 'cartHydrated' => false]
    && $nonceChecks[1] === ['sessionInitialized' => true, 'cartHydrated' => true],
    'Native-action nonce must verify consistently before and after session/cart initialization');
check(bqi_qa_is_allowed_cart_batch($validRequest, true, WC()->cart, WC()->session), 'Synthetic item in active session should pass candidate validation');
$unhydratedCart = new Cart(['synthetic-cart-key' => ['product_id' => 10]]);
check(!$unhydratedCart->hydrated
    && !bqi_qa_is_allowed_cart_batch($validRequest, true, $unhydratedCart, new Session('guest-a', true)),
    'Initialized session with an unhydrated cart must fail closed');

foreach ([
    ['foreign', 'foreign session cart key'],
    ['wrong-product', 'non-synthetic product'],
    ['no-session', 'missing active session'],
] as [$mode, $label]) {
    $wcLoadMode = $mode;
    $wcLoaded = false;
    $result = $beforeCallbacks(null, [], $validRequest);
    check($result instanceof WP_Error && $result->code === 'qa_rest_write_disabled', "Unapproved session/product accepted: $label");
}
$invalidNoncePayload = $batch;
$invalidNoncePayload['requests'][0]['headers']['Nonce'] = 'invalid-nonce';
$invalidNonceRequest = new Request('POST', '/wc/store/v1/batch', $invalidNoncePayload);
$wcLoaded = false;
$woo = (object) [];
$nonceChecks = [];
$result = $beforeCallbacks(null, [], $invalidNonceRequest);
check($result instanceof WP_Error && !$wcLoaded, 'Invalid nonce must be rejected before Woo session initialization');
check(count($nonceChecks) === 1 && $nonceChecks[0] === ['sessionInitialized' => false, 'cartHydrated' => false],
    'Invalid nonce should fail in the pre-initialization check');
$environment = 'production';
check(!bqi_qa_batch_candidate_enabled(), 'Feature gate must be staging-only');
$result = $filter($sentinel, null, new Request('POST', '/wc/store/v1/batch', $batch));
check($result instanceof WP_Error && $result->code === 'qa_rest_write_disabled', 'Batch must remain denied outside staging');
check($hooks['pre_http_request']() instanceof WP_Error, 'Outbound HTTP guard missing');
check($hooks['pre_wp_mail']() === false, 'Mail guard missing');
check($hooks['woocommerce_available_payment_gateways']() === [], 'Payment guard missing');
$errors = new CheckoutErrors();
$hooks['woocommerce_after_checkout_validation']([], $errors);
check($errors->codes === ['qa_no_checkout'], 'Classic checkout guard missing');
check($hooks['pre_option_blog_public']() === '0', 'Noindex guard missing');
echo "PASS: $count route/method/environment contracts and 5 safety controls\n";

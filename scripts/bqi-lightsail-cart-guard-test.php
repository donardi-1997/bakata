<?php
// Offline contract tests for the real MU plugin; no WordPress or AWS calls.
define('ABSPATH', __DIR__);
$hooks = [];
$environment = 'staging';
function add_filter($hook, $callback, $priority = 10, $args = 1) { global $hooks; $hooks[$hook] = $callback; }
function add_action($hook, $callback, $priority = 10, $args = 1) { add_filter($hook, $callback, $priority, $args); }
function wp_get_environment_type() { global $environment; return $environment; }
function __return_false() { return false; }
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
        private $url = []
    ) {}
    public function get_method() { return $this->method; }
    public function get_route() { return $this->route; }
    public function get_json_params() { return $this->body; }
    public function get_params() { return $this->body; }
    public function get_body() { return $this->rawBody ?? json_encode($this->body); }
    public function get_content_type() { return $this->contentType; }
    public function get_query_params() { return $this->query; }
    public function get_body_params() { return $this->form; }
    public function get_url_params() { return $this->url; }
}
class WC_Cart {}
class Cart extends WC_Cart {
    public function get_cart_contents() { return ['synthetic-cart-key' => ['product_id' => 10]]; }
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
$batch = [
    'requests' => [[
        'method' => 'POST',
        'path' => '/wc/store/v1/cart/remove-item',
        'body' => ['key' => 'synthetic-cart-key'],
    ]],
];
$cart = new Cart();
foreach ([
    [$batch, true, 'synthetic remove'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/cart/update-item',
        'body' => ['key' => 'synthetic-cart-key', 'quantity' => 2],
    ]]]), true, 'synthetic update'],
    [array_merge($batch, ['requests' => array_merge($batch['requests'], $batch['requests'])]), false, 'multi-op batch'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/checkout',
        'body' => ['key' => 'synthetic-cart-key'],
    ]]]), false, 'checkout batch'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/cart/remove-item',
        'body' => ['key' => 'other-session-key'],
    ]]]), false, 'foreign cart key'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/cart/update-item',
        'body' => ['key' => 'synthetic-cart-key', 'quantity' => 9],
    ]]]), false, 'out-of-range quantity'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/cart/remove-item',
        'body' => ['key' => 'synthetic-cart-key', 'extra' => true],
    ]]]), false, 'unexpected body parameter'],
    [array_merge($batch, ['requests' => (object) ['0' => $batch['requests'][0]]]), false, 'object instead of JSON array'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/cart/remove-item',
        'body' => ['key' => 10],
    ]]]), false, 'non-string cart key'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/cart/update-item',
        'body' => ['key' => 'synthetic-cart-key', 'quantity' => '2'],
    ]]]), false, 'numeric string quantity'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/cart/remove-item',
        'body' => ['key' => 'synthetic-cart-key'],
        'headers' => ['Nonce' => ['not-a-scalar']],
    ]]]), false, 'array nonce header'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/cart/remove-item',
        'body' => ['key' => 'synthetic-cart-key'],
        'headers' => ['Nonce' => 'n', 'nonce' => 'n'],
    ]]]), false, 'duplicate normalized headers'],
    [array_merge($batch, ['unexpected' => true]), false, 'unexpected root field'],
    [array_merge($batch, ['validation' => null]), false, 'null validation field'],
    [array_merge($batch, ['requests' => [[
        'method' => 'POST', 'path' => '/wc/store/v1/cart/remove-item',
        'body' => ['key' => 'synthetic-cart-key'], 'headers' => null,
    ]]]), false, 'null headers field'],
] as [$payload, $should_pass, $label]) {
    $environment = 'staging';
    $request = new Request('POST', '/wc/store/v1/batch', $payload);
    check(bqi_qa_is_allowed_cart_batch($request, true, $cart) === $should_pass, "Unexpected batch validation: $label");
    $result = $filter($sentinel, null, $request);
    check($result instanceof WP_Error && $result->code === 'qa_rest_write_disabled', "Batch was authorized by guard: $label");
}
$validRequest = new Request('POST', '/wc/store/v1/batch', $batch);
check(!bqi_qa_is_allowed_cart_batch($validRequest, true, null), 'Uninitialized cart must fail closed');
check(!bqi_qa_is_allowed_cart_batch($validRequest, false, $cart), 'Candidate must be disabled unless explicitly enabled');
$malformed = new Request('POST', '/wc/store/v1/batch', $batch, '{"requests":');
check(!bqi_qa_is_allowed_cart_batch($malformed, true, $cart), 'Malformed raw JSON must fail closed');
$duplicateJson = new Request('POST', '/wc/store/v1/batch', $batch, '{"requests":[],"requests":[]}');
check(!bqi_qa_is_allowed_cart_batch($duplicateJson, true, $cart), 'Duplicate JSON object keys must fail closed');
$queryRequest = new Request('POST', '/wc/store/v1/batch', $batch, null, ['value' => 'application/json'], ['unexpected' => 'x']);
check(!bqi_qa_is_allowed_cart_batch($queryRequest, true, $cart), 'Unexpected effective query parameter must fail closed');
$formRequest = new Request('POST', '/wc/store/v1/batch', $batch, null, ['value' => 'application/json'], [], ['unexpected' => 'x']);
check(!bqi_qa_is_allowed_cart_batch($formRequest, true, $cart), 'Unexpected form parameter must fail closed');
$contentTypeRequest = new Request('POST', '/wc/store/v1/batch', $batch, null, ['value' => 'text/plain']);
check(!bqi_qa_is_allowed_cart_batch($contentTypeRequest, true, $cart), 'Wrong JSON content type must fail closed');
$environment = 'production';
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

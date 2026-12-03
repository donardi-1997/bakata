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
    public function __construct(private $method, private $route) {}
    public function get_method() { return $this->method; }
    public function get_route() { return $this->route; }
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
check($hooks['pre_http_request']() instanceof WP_Error, 'Outbound HTTP guard missing');
check($hooks['pre_wp_mail']() === false, 'Mail guard missing');
check($hooks['woocommerce_available_payment_gateways']() === [], 'Payment guard missing');
$errors = new CheckoutErrors();
$hooks['woocommerce_after_checkout_validation']([], $errors);
check($errors->codes === ['qa_no_checkout'], 'Classic checkout guard missing');
check($hooks['pre_option_blog_public']() === '0', 'Noindex guard missing');
echo "PASS: $count route/method/environment contracts and 5 safety controls\n";

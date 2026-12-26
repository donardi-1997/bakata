<?php
// Isolated policy fixtures for the sales mode of the MU guard; never load WordPress or contact a provider.
define('ABSPATH', '/synthetic/');
class WP_Error {
    public function __construct(public $code, public $message, public $data) {}
}
class FixtureDenied extends RuntimeException {}
class FixtureRequest {
    public function __construct(private string $method, private string $route, private ?array $json = null) {}
    public function get_method() { return $this->method; }
    public function get_route() { return $this->route; }
    public function get_json_params() { return $this->json; }
    public function get_param($k) { return $this->json[$k] ?? null; }
}
$GLOBALS['fixture_admin'] = false;
$GLOBALS['fixture_cap'] = false;
$GLOBALS['fixture_logged_in'] = false;
$GLOBALS['fixture_ajax'] = false;
$GLOBALS['pagenow'] = 'index.php';
$GLOBALS['fixture_hooks'] = [];
function add_action(...$args) { $GLOBALS['fixture_hooks'][$args[0]][] = $args; }
function add_filter(...$args) { $GLOBALS['fixture_hooks'][$args[0]][] = $args; }
function is_admin(){return $GLOBALS['fixture_admin'];}
function current_user_can($cap){return $cap==='manage_options' && $GLOBALS['fixture_cap'];}
function is_user_logged_in(){return $GLOBALS['fixture_logged_in'];}
function wp_doing_ajax(){return $GLOBALS['fixture_ajax'];}
function wp_die($message,$title,$args){throw new FixtureDenied((string)$args['response']);}
function auth_redirect(){throw new FixtureDenied('redirect');}
function is_wp_error($result){return $result instanceof WP_Error;}
function check($ok, $label = ''){if(!$ok)throw new RuntimeException('fixture assertion failed: ' . $label);}
require __DIR__.'/../infra/nginx/prelaunch/bakata-mvp-admin-guard.php';

const SIGNAL = 'bakata-sales=open-v1';
function sales(bool $on, string $value = SIGNAL): void {
    unset($_SERVER['HTTP_FORWARDED']);
    if ($on) { $_SERVER['HTTP_FORWARDED'] = $value; }
}
function denied(string $method, string $route, ?array $json = null): bool {
    fresh();  // every call is a request of its own
    $r = bakata_mvp_sales_pre_dispatch(null, null, new FixtureRequest($method, $route, $json));
    return $r instanceof WP_Error && ($r->data['status'] ?? 0) === 403;
}
function passed(string $method, string $route, ?array $json = null): bool {
    fresh();
    return bakata_mvp_sales_pre_dispatch(null, null, new FixtureRequest($method, $route, $json)) === null;
}
function batch(array $items): array { return ['requests' => $items]; }
function item(string $path, string $method = 'POST'): array { return ['path' => $path, 'method' => $method, 'body' => []]; }

// The pairs of route and method a browser trace needed, and nothing else (docs/open-sales.md says which step needs each).
const ALLOWED = [
    ['POST', '/wc/store/v1/cart/update-item'],
    ['POST', '/wc/store/v1/batch'],
    ['POST', '/wc/store/v1/checkout'],
    ['PUT', '/wc/store/v1/checkout'],
];
// What a batch may carry, and only inside a batch.
const BATCH_ITEMS = ['/wc/store/v1/cart/remove-item', '/wc/store/v1/cart/update-customer', '/wc/store/v1/cart/extensions',
    '/wc/store/v1/cart/select-shipping-rate'];
const CART_POSTS = BATCH_ITEMS;
function fresh(): void { unset($GLOBALS['bakata_mvp_sales_batch_checked']); }

// 1. Off by default: installing the new guard changes nothing.
sales(false);
check(bakata_mvp_sales_open() === false, 'off without the signal');
check(bakata_mvp_rest_guard(null) instanceof WP_Error, 'anonymous REST closed without the signal');
foreach (ALLOWED as [$m, $r]) { check(passed($m, $r), "pre_dispatch does nothing while off $m $r"); }
foreach (['bakata-sales=open', 'Bakata-Sales=open-v1', 'for=1.2.3.4;bakata-sales=open-v1', 'bakata-sales=open-v1; for=1', ' bakata-sales=open-v1', 'bakata-sales=open-v1 ', '1', 'true', ''] as $value) {
    sales(true, $value);
    check(bakata_mvp_sales_open() === false, 'not the exact signal: ' . json_encode($value));
    check(bakata_mvp_rest_guard(null) instanceof WP_Error, 'still closed: ' . json_encode($value));
}
// What a visitor can send is never the signal.
sales(false);
$_SERVER['HTTP_X_BAKATA_SALES'] = SIGNAL; $_SERVER['HTTP_X_FORWARDED_HOST'] = SIGNAL;
check(bakata_mvp_sales_open() === false, 'other headers are not the signal');
unset($_SERVER['HTTP_X_BAKATA_SALES'], $_SERVER['HTTP_X_FORWARDED_HOST']);

// 2. On: the exact pairs pass, and the REST closed baseline opens only to reach them.
sales(true);
check(bakata_mvp_sales_open() === true, 'on with the exact signal');
check(bakata_mvp_rest_guard(null) === null, 'anonymous REST reaches the route filter');
$err = new WP_Error('rest_cookie_invalid_nonce', 'synthetic', ['status' => 403]);
check(bakata_mvp_rest_guard($err) === $err, 'an earlier error stays');
foreach (ALLOWED as [$m, $r]) { check(passed($m, $r, $r === "/wc/store/v1/batch" ? batch([item("/wc/store/v1/cart/update-customer")]) : null), "allowed $m $r"); }
foreach (ALLOWED as [$m, $r]) {
    foreach (['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS', 'get', 'Post', ''] as $other) {
        if ($other === $m) { continue; }
        $same = array_filter(ALLOWED, fn($a) => $a[1] === $r && $a[0] === $other);
        if (!$same) { check(denied($other, $r), "denied $other $r"); }
    }
}
foreach ([
    '/wc/store/v1/cart', '/wc/store/v1/checkout/', '/wc/store/v1/cart/remove-item', '/wc/store/v1/cart/update-customer',
    '/wc/store/v1/cart/extensions', '/wc/store/v1/cart/select-shipping-rate',
    '/wp/v2/users', '/wp/v2/posts', '/wp/v2', '/', '', '/wc/store/v1', '/wc/store/v1/products', '/wc/store/v1/cart/items', '/wc/store/v1/cart/add-item',
    '/wc/store/v1/cart/apply-coupon', '/wc/store/v1/cart/coupons', '/wc/store/v1/order/1', '/wc/store/v1/checkout/1', '/wc/v3/orders', '/wc/v3/system_status',
    '/wc/store/v1/cart//', '/wc/store/v1/cart/update-item/', '/wc/store/v1/cart/update-item/x', '/wc/store/v1/cart%2fupdate-item',
    '/wc/store/v1/cart/%75pdate-item', '/wc/store/v1/cart/update-item?x=1', '/wc/store/v1/cart/update-item#x', '/wc/store/v2/cart', '/wc/store/cart',
    '/dropify/v1/import', '/bakata/v1/mercadopago/payment', '/wc/store/v1/batch/', '/wc-admin/options', '/jetpack/v4', '/oembed/1.0/embed',
    "/wc/store/v1/cart\0", '/wc/store/v1/cart ', ' /wc/store/v1/cart',
] as $route) {
    foreach (['GET', 'POST', 'PUT', 'DELETE'] as $m) { check(denied($m, $route), "denied $m " . json_encode($route)); }
}
// Route matching in WordPress ignores case: the same route in another case is the same route, nothing else is.
check(passed('POST', '/WC/Store/V1/Cart/Update-Item'), 'same allowed route in another case');
check(denied('POST', '/WC/Store/V1/Cart/Add-Item'), 'other route in another case');
check(denied('POST', '/WP/V2/Users'), 'users in another case');

// 3. Batches are checked item by item.
$ok = batch(array_map(fn($p) => item($p), CART_POSTS));
check(passed('POST', '/wc/store/v1/batch', $ok), 'a batch of cart routes passes');
check(passed('POST', '/wc/store/v1/batch', batch([item('/wc/store/v1/cart/update-customer')])), 'single item batch');
check(passed('POST', '/wc/store/v1/batch', batch([['path' => '/wc/store/v1/cart/remove-item']])), 'item without method is a POST for WooCommerce');
check(passed('POST', '/wc/store/v1/batch', batch([item('/WC/store/v1/cart/UPDATE-customer')])), 'item route in another case is the same route');
foreach ([
    'checkout' => [item('/wc/store/v1/cart/update-customer'), item('/wc/store/v1/checkout')],
    'users' => [item('/wp/v2/users')],
    'users after good ones' => [item('/wc/store/v1/cart/update-customer'), item('/wc/store/v1/cart/remove-item'), item('/wp/v2/users', 'POST')],
    'update-item is not a batch item' => [item('/wc/store/v1/cart/update-item')],
    'cart read' => [item('/wc/store/v1/cart', 'GET')],
    'nested batch' => [item('/wc/store/v1/batch')],
    'put' => [item('/wc/store/v1/cart/update-customer', 'PUT')],
    'delete' => [item('/wc/store/v1/cart/update-customer', 'DELETE')],
    'lowercase method name' => [item('/wc/store/v1/cart/update-customer', 'post')],
    'query' => [item('/wc/store/v1/cart/update-customer?_method=DELETE')],
    'fragment' => [item('/wc/store/v1/cart/update-customer#a')],
    'absolute url' => [item('https://bakata.store/wp-json/wc/store/v1/cart/update-customer')],
    'encoded' => [item('/wc/store/v1/cart/%75pdate-item')],
    'trailing slash' => [item('/wc/store/v1/cart/update-customer/')],
    'no path' => [['method' => 'POST']],
    'path not a string' => [['path' => ['/wc/store/v1/cart/update-customer'], 'method' => 'POST']],
    'path null' => [['path' => null]],
    'method not a string' => [['path' => '/wc/store/v1/cart/update-customer', 'method' => ['POST']]],
    'item not an array' => ['/wc/store/v1/cart/update-customer'],
    'item null' => [null],
    'empty item' => [[]],
    'empty list' => [],
] as $label => $items) {
    check(denied('POST', '/wc/store/v1/batch', batch($items)), "batch denied: $label");
}
check(denied('POST', '/wc/store/v1/batch', ['requests' => 'x']), 'requests not a list');
check(denied('POST', '/wc/store/v1/batch', ['requests' => ['a' => item('/wc/store/v1/cart/update-customer')]]), 'requests with keys');
check(denied('POST', '/wc/store/v1/batch', []), 'no requests');
check(denied('POST', '/wc/store/v1/batch', null), 'no body');
check(denied('POST', '/wc/store/v1/batch', batch(array_fill(0, 26, item('/wc/store/v1/cart/update-customer')))), 'more than 25 items');
check(passed('POST', '/wc/store/v1/batch', batch(array_fill(0, 25, item('/wc/store/v1/cart/update-customer')))), '25 items');
check(denied('POST', '/wc/store/v1/batch', ['requests' => [item('/wc/store/v1/cart/update-customer')], 'extra' => 1]) === false, 'other batch fields are WooCommerce parameters, not routes');

// WordPress serves each item with a dispatch of its own, which comes back here: allowed only inside a checked batch.
fresh();
foreach (BATCH_ITEMS as $inner) { check(denied('POST', $inner), "alone, $inner is closed"); }
fresh();
check(bakata_mvp_sales_pre_dispatch(null, null, new FixtureRequest('POST', '/wc/store/v1/batch', batch([item('/wc/store/v1/cart/remove-item')]))) === null, 'batch checked');
foreach (BATCH_ITEMS as $inner) {
    check(bakata_mvp_sales_pre_dispatch(null, null, new FixtureRequest('POST', $inner)) === null, "inside a checked batch, $inner passes");
}
foreach ([['GET', '/wc/store/v1/cart/remove-item'], ['PUT', '/wc/store/v1/cart/remove-item'], ['POST', '/wp/v2/users'], ['POST', '/wc/store/v1/cart/add-item'],
          ['POST', '/wc/store/v1/cart/update-item/'], ['GET', '/wc/store/v1/cart'], ['POST', '/wc/store/v1/batch']] as [$m, $r]) {
    $e = bakata_mvp_sales_pre_dispatch(null, null, new FixtureRequest($m, $r, batch([item('/wp/v2/users')])));
    check($e instanceof WP_Error, "inside a checked batch, $m $r is still closed");
}
fresh();
check(denied('POST', '/wc/store/v1/batch', batch([item('/wp/v2/users')])), 'a refused batch');
check(bakata_mvp_sales_pre_dispatch(null, null, new FixtureRequest('POST', '/wc/store/v1/cart/remove-item')) instanceof WP_Error, 'a refused batch opens nothing for its items');
fresh();

// 3b. WordPress takes its routing variables from the POST body too, where nginx does not look: a guest in sales mode
// never posts one (rest_route would reach any allowed Store API pair through the page limit; wc-api picks a callback).
const WP_VARS = ['m', 'p', 's', 'page', 'name', 'post_type', 'rest_route', 'wc-api', 'order-pay', 'product_cat'];
function posted(array $body, bool $on = true): bool {
    sales($on); $_POST = $body;
    try { bakata_mvp_sales_query_vars(WP_VARS); return true; } catch (FixtureDenied $e) { return false; } finally { $_POST = []; }
}
foreach (['rest_route', 'wc-api', 'wc-ajax', 'p', 'post_type', 'order-pay', 'product_cat'] as $name) {
    check(!posted([$name => '/wc/store/v1/checkout']), "guest POST carrying $name is refused");
}
check(!posted(['rest_route' => ['/x'], 'quantity' => '1']), 'rest_route as an array is refused');
check(!posted(['add-to-cart' => '5', 'wc-api' => 'WC_Gateway_Paypal']), 'a routing name among legitimate fields is refused');
check(posted(['add-to-cart' => '5', 'quantity' => '1', 'product_id' => '5', 'variation_id' => '0', 'attribute_pa_color' => 'rojo']), 'add-to-cart form passes');
check(posted(['cart' => ['abc' => ['qty' => '2']], 'update_cart' => 'Update', 'woocommerce-cart-nonce' => 'x', '_wp_http_referer' => '/cart/']), 'cart form passes');
check(posted(['data' => ['id' => '7'], 'type' => 'payment', 'id' => '9']), 'payment notice body passes');
check(posted(['rest_route' => '/x'], false), 'showcase and closed mode: nothing changes');
$GLOBALS['fixture_logged_in'] = true; $GLOBALS['fixture_cap'] = true;
check(posted(['rest_route' => '/wp/v2/users']), 'administrator is not restricted');
$GLOBALS['fixture_logged_in'] = false; $GLOBALS['fixture_cap'] = false;
check(bakata_mvp_sales_query_vars(['a']) === ['a'], 'the variable list is returned untouched');
check(in_array(PHP_INT_MAX, array_column($GLOBALS['fixture_hooks']['query_vars'] ?? [], 2), true), 'checked after every plugin has added its variables');

// 4. Administrators keep everything, in both modes.
$GLOBALS['fixture_logged_in'] = true; $GLOBALS['fixture_cap'] = true;
foreach ([false, true] as $on) {
    sales($on);
    check(bakata_mvp_rest_guard(null) === null, 'admin REST open, sales ' . json_encode($on));
    check(passed('POST', '/wp/v2/users'), 'admin reaches any route, sales ' . json_encode($on));
    check(passed('POST', '/wc/store/v1/batch', batch([item('/wp/v2/users')])), 'admin batch, sales ' . json_encode($on));
}
// A signed-in customer is not an administrator.
$GLOBALS['fixture_cap'] = false; sales(true);
check(denied('GET', '/wp/v2/users'), 'logged-in non-admin gets no extra REST');
$GLOBALS['fixture_logged_in'] = false;

// 5. The AJAX and admin block stays exactly as it was, with sales on.
sales(true);
$GLOBALS['fixture_admin'] = true; $GLOBALS['fixture_ajax'] = true; $GLOBALS['pagenow'] = 'admin-ajax.php';
try { bakata_mvp_admin_guard(); check(false, 'ajax stayed open'); } catch (FixtureDenied $e) { check($e->getMessage() === '403', 'anonymous admin-ajax is 403 with sales on'); }
$GLOBALS['fixture_ajax'] = false;
foreach (['admin-post.php', 'async-upload.php'] as $page) {
    $GLOBALS['pagenow'] = $page;
    try { bakata_mvp_admin_guard(); check(false, "$page stayed open"); } catch (FixtureDenied $e) { check($e->getMessage() === '403', "$page is 403 with sales on"); }
}
$GLOBALS['pagenow'] = 'index.php';
try { bakata_mvp_admin_guard(); check(false, 'admin stayed open'); } catch (FixtureDenied $e) { check($e->getMessage() === 'redirect', 'wp-admin redirects to login with sales on'); }
$GLOBALS['fixture_admin'] = false;
bakata_mvp_admin_guard();

// 6. Hooks: the route filter runs before any other, the baseline stays last, application passwords stay off.
$prio = [];
foreach ($GLOBALS['fixture_hooks'] as $hook => $rows) { foreach ($rows as $row) { $prio[$hook][] = $row[2] ?? 10; } }
check(in_array(PHP_INT_MIN, $prio['rest_pre_dispatch'] ?? [], true), 'route filter is first on rest_pre_dispatch');
check(in_array(PHP_INT_MAX, $prio['rest_authentication_errors'] ?? [], true), 'baseline stays last');
check(isset($prio['wp_is_application_passwords_available']), 'application passwords stay off');

echo "OPEN_SALES_GUARD_FIXTURES_PASS\n";

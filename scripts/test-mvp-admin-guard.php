<?php
// Isolated policy fixtures; never load WordPress or contact a provider.
define('ABSPATH', '/synthetic/');
class WP_Error {
    public function __construct(public $code, public $message, public $data) {}
}
class FixtureDenied extends RuntimeException {}
$GLOBALS['fixture_admin']=true;
$GLOBALS['fixture_cap']=false;
$GLOBALS['fixture_logged_in']=false;
$GLOBALS['fixture_ajax']=true;
$GLOBALS['pagenow']='admin-ajax.php';
function add_action(...$args) {}
function add_filter(...$args) {}
function is_admin(){return $GLOBALS['fixture_admin'];}
function current_user_can($cap){return $cap==='manage_options' && $GLOBALS['fixture_cap'];}
function is_user_logged_in(){return $GLOBALS['fixture_logged_in'];}
function wp_doing_ajax(){return $GLOBALS['fixture_ajax'];}
function wp_die($message,$title,$args){throw new FixtureDenied((string)$args['response']);}
function auth_redirect(){throw new FixtureDenied('redirect');}
function is_wp_error($result){return $result instanceof WP_Error;}
function check($ok){if(!$ok)throw new RuntimeException('fixture assertion failed');}
require __DIR__.'/../infra/nginx/prelaunch/bakata-mvp-admin-guard.php';
function denied($expected){
    try { bakata_mvp_admin_guard(); }
    catch(FixtureDenied $e){check($e->getMessage()===$expected);return;}
    throw new RuntimeException('unexpected authorization');
}
denied('403');
$GLOBALS['fixture_ajax']=false;
foreach(['admin-post.php','async-upload.php'] as $page){
    $GLOBALS['pagenow']=$page;denied('403');
}
$GLOBALS['pagenow']='index.php';denied('redirect');
$GLOBALS['fixture_logged_in']=true;denied('403');
$GLOBALS['fixture_cap']=true;bakata_mvp_admin_guard();
check(bakata_mvp_rest_guard(null)===null);
$err=new WP_Error('rest_cookie_invalid_nonce','synthetic',['status'=>403]);
check(bakata_mvp_rest_guard($err)===$err);
$GLOBALS['fixture_cap']=false;
check(bakata_mvp_rest_guard(null) instanceof WP_Error);
$GLOBALS['fixture_logged_in']=false;
check(bakata_mvp_rest_guard(true) instanceof WP_Error);
$GLOBALS['fixture_admin']=false;bakata_mvp_admin_guard();

// The WhatsApp webhook is the one route Meta calls. It is open for GET and POST, exact route, in every mode;
// it checks the verify token and the signature by itself. Nothing else opens.
class FixtureRequest {
    public function __construct(public $method, public $route, public $params = []) {}
    public function get_method() { return $this->method; }
    public function get_route() { return $this->route; }
    public function get_param($key) { return $this->params[$key] ?? null; }
}
function as_request($method, $route) {
    $_SERVER['REQUEST_METHOD'] = $method;
    $GLOBALS['wp'] = (object) ['query_vars' => ['rest_route' => $route]];
    unset($GLOBALS['bakata_mvp_webhook_open']);
}
$GLOBALS['fixture_cap'] = false; $GLOBALS['fixture_logged_in'] = false;
$webhook = '/bakata-bcc/v1/webhook';
$closed = [['PUT', $webhook], ['DELETE', $webhook], ['PATCH', $webhook], ['GET', $webhook . '/'], ['GET', '/Bakata-BCC/v1/webhook'],
    ['GET', $webhook . '/x'], ['GET', $webhook . '2'], ['POST', '/bakata-bcc/v1/other'], ['GET', '/wp/v2/users'], ['POST', '/wc/store/v1/checkout']];
// Showcase mode: no sales signal.
unset($_SERVER['HTTP_FORWARDED']);
foreach (['GET', 'POST'] as $method) {
    as_request($method, $webhook);
    check(bakata_mvp_rest_guard(null) === null);
    check(bakata_mvp_webhook_pre_dispatch(null, null, new FixtureRequest($method, $webhook)) === null);
}
foreach ($closed as [$method, $route]) {
    as_request($method, $route);
    check(bakata_mvp_rest_guard(null) instanceof WP_Error);
}
// What got in as the webhook is dispatched only as the webhook, whatever the final method or route turn out to be.
as_request('POST', $webhook);
check(bakata_mvp_rest_guard(null) === null);
foreach ([['DELETE', $webhook], ['POST', '/wp/v2/users'], ['GET', '/wc/store/v1/cart']] as [$method, $route]) {
    check(bakata_mvp_webhook_pre_dispatch(null, null, new FixtureRequest($method, $route)) instanceof WP_Error);
}
// Sales mode: the webhook passes the route filter of the shop; the rest stays as it was.
$_SERVER['HTTP_FORWARDED'] = BAKATA_MVP_SALES_SIGNAL;
// WordPress strips a trailing slash before dispatch: what came in as ".../webhook/" reaches the filter as the webhook
// without the flag that only the exact incoming spelling sets, so the shop filter must not open it.
unset($GLOBALS['bakata_mvp_webhook_open']);
check(bakata_mvp_sales_pre_dispatch(null, null, new FixtureRequest('GET', $webhook)) instanceof WP_Error);
foreach (['GET', 'POST'] as $method) {
    as_request($method, $webhook); $_SERVER['HTTP_FORWARDED'] = BAKATA_MVP_SALES_SIGNAL;
    check(bakata_mvp_rest_guard(null) === null);
    check(bakata_mvp_sales_pre_dispatch(null, null, new FixtureRequest($method, $webhook)) === null);
}
unset($GLOBALS['bakata_mvp_webhook_open']);
foreach ($closed as [$method, $route]) {
    if ($method . ' ' . $route === 'POST /wc/store/v1/checkout') { continue; } // a route that guests need to buy
    check(bakata_mvp_sales_pre_dispatch(null, null, new FixtureRequest($method, $route)) instanceof WP_Error);
}
check(bakata_mvp_sales_pre_dispatch(null, null, new FixtureRequest('GET', '/wc/store/v1/products')) instanceof WP_Error);
check(bakata_mvp_sales_pre_dispatch(null, null, new FixtureRequest('POST', '/wc/store/v1/checkout')) === null);
unset($_SERVER['HTTP_FORWARDED'], $GLOBALS['bakata_mvp_webhook_open']);
// An administrator is never narrowed down to the webhook.
$GLOBALS['fixture_logged_in'] = true; $GLOBALS['fixture_cap'] = true;
as_request('GET', '/wp/v2/users');
check(bakata_mvp_rest_guard(null) === null);
echo "MVP_ADMIN_GUARD_FIXTURES_PASS\n";

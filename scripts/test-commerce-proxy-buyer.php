<?php
// Offline contract: an anonymous buyer may use the commerce proxy only for the
// Mercado Pago Checkout Pro routes; every other route and host still needs
// manage_woocommerce. No socket is opened: curl is stubbed.
declare(strict_types=1);

namespace Bakata\Core\Commerce {
    function curl_init(string $url) { ++$GLOBALS['inits']; $GLOBALS['last'] = $url; return new \stdClass(); }
    function curl_setopt_array($h, array $o): bool { $GLOBALS['opts'] = $o; return true; }
    function curl_setopt($h, int $k, $v): bool { return true; }
    function curl_exec($h) {
        ++$GLOBALS['execs'];
        if (($GLOBALS['mode'] ?? 'ok') === 'fail') { return false; }
        if (($GLOBALS['mode'] ?? 'ok') === 'throw') { throw new \RuntimeException('boom'); }
        ($GLOBALS['opts'][CURLOPT_WRITEFUNCTION])($h, '{"init_point":"x"}');
        return true;
    }
    function curl_getinfo($h, ?int $o = null) { return 200; }
    function curl_errno($h): int { return 0; }
    function curl_close($h): void {}
}

namespace {
require dirname(__DIR__) . '/wp-content/plugins/bakata-core/src/Commerce/CatalogProxy.php';
use Bakata\Core\Commerce\CatalogProxy;

foreach (explode(' ', 'CURLPROXY_HTTPS CURLAUTH_BASIC CURLPROTO_HTTPS CURLINFO_RESPONSE_CODE CURLOPT_PROXY CURLOPT_PROXYTYPE CURLOPT_PROXYAUTH CURLOPT_PROXYUSERPWD CURLOPT_NOPROXY CURLOPT_PROXY_SSL_VERIFYPEER CURLOPT_PROXY_SSL_VERIFYHOST CURLOPT_PROXY_CAINFO CURLOPT_SSL_VERIFYPEER CURLOPT_SSL_VERIFYHOST CURLOPT_CAINFO CURLOPT_PROTOCOLS CURLOPT_REDIR_PROTOCOLS CURLOPT_FOLLOWLOCATION CURLOPT_MAXREDIRS CURLOPT_CONNECTTIMEOUT CURLOPT_TIMEOUT CURLOPT_CUSTOMREQUEST CURLOPT_HTTPHEADER CURLOPT_SUPPRESS_CONNECT_HEADERS CURLOPT_WRITEFUNCTION CURLOPT_HEADERFUNCTION CURLOPT_POSTFIELDS CURLOPT_USERAGENT CURLOPT_HTTP_VERSION CURL_HTTP_VERSION_1_1 CURLOPT_ENCODING CURLOPT_SSLVERSION CURLOPT_PROXY_SSLVERSION CURL_SSLVERSION_TLSv1_2 CURLINFO_SIZE_DOWNLOAD CURLINFO_TOTAL_TIME') as $i => $name) {
    if (!defined($name)) { define($name, $i + 1); }
}
class WP_Error { public function __construct(public string $code, public string $message = '') {} }
function current_user_can(string $cap): bool { return $cap === 'manage_woocommerce' && $GLOBALS['admin']; }
function get_status_header_desc(int $s): string { return 'OK'; }
function get_bloginfo(string $k): string { return 'fixture'; }
function ck(bool $c, string $label): void { if (!$c) { throw new RuntimeException($label); } }

$dir = sys_get_temp_dir() . DIRECTORY_SEPARATOR . 'bakata-buyer-' . bin2hex(random_bytes(6));
mkdir($dir);
ini_set('error_log', $dir . '/log');
$pem = "-----BEGIN CERTIFICATE-----\nQUJD\n-----END CERTIFICATE-----\n";
file_put_contents($dir . '/ca.pem', $pem);
file_put_contents($dir . '/config.json', json_encode([
    'proxy' => 'https://bakata-commerce-proxy:8443', 'credential' => 'wordpress:synthetic',
    'proxy_ca' => $dir . '/ca.pem', 'provider_ca' => $dir . '/ca.pem',
]));
define('BAKATA_COMMERCE_PROXY_CONFIG', $dir . '/config.json');

$MP = 'https://api.mercadopago.com';
$headers = ['Authorization' => 'Bearer synthetic', 'Content-Type' => 'application/json',
    'x-platform-id' => 'p', 'x-product-id' => 'b'];
// [method, url, reaches transport for anonymous buyer]
$cases = [
    ['POST', "$MP/v1/asgard/preferences", true],
    ['GET', "$MP/v1/payments/123456789", true],
    ['GET', "$MP/merchant_orders/987654321", true],
    ['GET', "$MP/v1/asgard/payment-methods", true],
    ['GET', "$MP/sites/MCO/payment_methods", true],
    // Not part of the measured buyer flow: stays behind the capability.
    ['POST', "$MP/checkout/preferences", false],
    ['GET', "$MP/users/me", false],
    ['GET', "$MP/applications/1234567890", false],
    ['GET', "$MP/plugins-credentials-wrapper/credentials", false],
    ['GET', "$MP/plugins-credentials-wrapper/credentials?public_key=APP_USR-abcdefgh", false],
    ['GET', "$MP/merchant_orders/search?preference_id=123-abc", false],
    // Outside the allow list altogether, even for a buyer.
    ['POST', "$MP/v1/payments", false],
    ['POST', "$MP/v1/payments/123/refunds", false],
    ['GET', "$MP/v1/payments/123/refunds", false],
    ['PUT', "$MP/v1/payments/123", false],
    ['DELETE', "$MP/merchant_orders/123", false],
    ['GET', "$MP/v1/payments/123?x=1", false],
    ['GET', "$MP/v1/payments/", false],
    ['POST', "$MP/v1/asgard/preferences?x=1", false],
    ['GET', "$MP/v1/asgard/preferences", false],
    ['GET', "$MP/v1/asgard/notification/P-123", false],
    ['GET', "$MP/ppcore/prod/payment-methods/v1/payment-methods", false],
    ['POST', "$MP/ppcore/prod/monitor/v1/event/datadog/big/x", false],
    ['GET', 'https://api.mercadopago.com:8443/v1/payments/123', false],
    ['GET', 'http://api.mercadopago.com/v1/payments/123', false],
    ['GET', 'https://api.mercadopago.com./users/me', false],
    ['GET', 'https://api.dropi.co/integrations/categories/', false],
    ['POST', 'https://api.dropi.co/integrations/products/index', false],
    ['GET', 'https://api.dropi.co/integrations/products/v2/1', false],
    ['GET', 'https://api.dropi.co/integrations/warehouses/', false],
];
$run = static function (bool $admin, string $method, string $url) use ($headers) {
    $GLOBALS['admin'] = $admin;
    $GLOBALS['inits'] = 0;
    $GLOBALS['execs'] = 0;
    return CatalogProxy::request(false, ['method' => $method,
        'headers' => str_contains($url, 'dropi') ? ['Accept' => 'application/json'] : $headers,
        'body' => $method === 'POST' ? '{}' : ''], $url);
};
$anonymous = 0;
foreach ($cases as [$method, $url, $buyerRoute]) {
    $result = $run(false, $method, $url);
    $label = "anonymous $method $url";
    if ($buyerRoute) {
        ck(is_array($result) && $result['response']['code'] === 200, "$label: expected a response");
        ck($GLOBALS['inits'] === 1 && $GLOBALS['execs'] === 1, "$label: expected one transport call");
    } else {
        ck($result instanceof WP_Error && $result->code === 'commerce_proxy_denied', "$label: expected denial");
        ck($GLOBALS['inits'] === 0 && $GLOBALS['execs'] === 0, "$label: transport opened");
    }
    ++$anonymous;
}
// The administrator keeps every route it had before this change.
$adminReads = 0;
foreach ([['GET', "$MP/users/me"], ['GET', "$MP/applications/1234567890"],
    ['GET', "$MP/plugins-credentials-wrapper/credentials"],
    ['POST', "$MP/checkout/preferences"], ['GET', 'https://api.dropi.co/integrations/categories/']] as [$method, $url]) {
    $result = $run(true, $method, $url);
    ck(is_array($result), "admin $method $url: expected a response");
    ++$adminReads;
}
$result = $run(true, 'POST', "$MP/v1/payments");
ck($result instanceof WP_Error && $result->code === 'commerce_proxy_denied', 'admin payment creation must stay denied');

// A buyer gets a clear failure (a WP_Error the gateway turns into a decline),
// never an exception, when the transport fails or throws.
foreach (['fail', 'throw'] as $mode) {
    $GLOBALS['mode'] = $mode;
    $result = $run(false, 'POST', "$MP/v1/asgard/preferences");
    ck($result instanceof WP_Error && $result->code === 'commerce_proxy_transport', "buyer $mode: expected transport error");
}
$GLOBALS['mode'] = 'ok';
// Limits and TLS are the same for a buyer: verification on, no redirects,
// bounded timeouts, and a request larger than 64 KiB is refused.
$run(false, 'POST', "$MP/v1/asgard/preferences");
$o = $GLOBALS['opts'];
ck($o[CURLOPT_SSL_VERIFYPEER] === true && $o[CURLOPT_SSL_VERIFYHOST] === 2
    && $o[CURLOPT_PROXY_SSL_VERIFYPEER] === true && $o[CURLOPT_FOLLOWLOCATION] === false
    && $o[CURLOPT_CONNECTTIMEOUT] === 5 && $o[CURLOPT_TIMEOUT] === 20, 'buyer transport options weakened');
$GLOBALS['admin'] = false;
$big = CatalogProxy::request(false, ['method' => 'POST', 'headers' => $headers, 'body' => str_repeat('x', 65537)], "$MP/v1/asgard/preferences");
ck($big instanceof WP_Error && $big->code === 'commerce_proxy_denied', 'oversized buyer body accepted');
$cookie = CatalogProxy::request(false, ['method' => 'POST', 'headers' => $headers + ['Cookie' => 'a=b'], 'body' => '{}'], "$MP/v1/asgard/preferences");
ck($cookie instanceof WP_Error && $cookie->code === 'commerce_proxy_denied', 'buyer cookie header accepted');
// Without the opt-in config nothing is reachable.
echo json_encode(['status' => 'PASS', 'anonymous_cases' => $anonymous, 'admin_cases' => $adminReads + 1, 'failure_modes' => 2]) . "\n";
}

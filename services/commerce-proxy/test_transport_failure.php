<?php
// Standalone fault injection. Run with php -n; no actual network or WordPress.
declare(strict_types=1);
if (extension_loaded('curl')) {
    throw new RuntimeException('Run with php -n (without real cURL)');
}
require dirname(__DIR__, 2) . '/wp-content/plugins/bakata-core/src/Commerce/CatalogProxy.php';
use Bakata\Core\Commerce\CatalogProxy;
foreach (explode(' ', 'CURLPROXY_HTTPS CURLAUTH_BASIC CURLPROTO_HTTPS CURLINFO_RESPONSE_CODE CURLOPT_PROXY CURLOPT_PROXYTYPE CURLOPT_PROXYAUTH CURLOPT_PROXYUSERPWD CURLOPT_NOPROXY CURLOPT_PROXY_SSL_VERIFYPEER CURLOPT_PROXY_SSL_VERIFYHOST CURLOPT_PROXY_CAINFO CURLOPT_SSL_VERIFYPEER CURLOPT_SSL_VERIFYHOST CURLOPT_CAINFO CURLOPT_PROTOCOLS CURLOPT_REDIR_PROTOCOLS CURLOPT_FOLLOWLOCATION CURLOPT_MAXREDIRS CURLOPT_CONNECTTIMEOUT CURLOPT_TIMEOUT CURLOPT_CUSTOMREQUEST CURLOPT_HTTPHEADER CURLOPT_SUPPRESS_CONNECT_HEADERS CURLOPT_WRITEFUNCTION CURLOPT_HEADERFUNCTION CURLOPT_POSTFIELDS CURLOPT_USERAGENT CURLOPT_HTTP_VERSION CURL_HTTP_VERSION_1_1 CURLOPT_ENCODING') as $i => $name) {
    define($name, $i + 1);
}
class WP_Error {
    public function __construct(public string $code, public string $message = '') {}
}
function current_user_can(string $cap): bool {
    return $cap === 'manage_woocommerce' && ($GLOBALS['can'] ?? true);
}
function get_status_header_desc(int $status): string { return $status === 200 ? 'OK' : 'Unknown'; }
function get_bloginfo(string $key): string { return 'fixture'; }
function curl_init(string $url): object {
    ++$GLOBALS['inits'];
    $GLOBALS['url'] = $url;
    return new stdClass();
}
function curl_setopt_array(object $h, array $options): bool {
    $GLOBALS['options'] = $options;
    if ($GLOBALS['mode'] === 'throw') {
        throw new RuntimeException('synthetic-sensitive-error');
    }
    return $GLOBALS['mode'] !== 'array-false';
}
function curl_setopt(object $h, int $option, mixed $value): bool {
    $GLOBALS['option'] = [$option, $value];
    return $GLOBALS['mode'] !== 'post-false';
}
function curl_exec(object $h): bool {
    ++$GLOBALS['execs'];
    if ($GLOBALS['mode'] !== 'success') {
        return false; // No socket is ever opened in this harness.
    }
    $options = $GLOBALS['options'];
    $options[CURLOPT_HEADERFUNCTION]($h, "HTTP/1.1 200 OK\r\n");
    $options[CURLOPT_HEADERFUNCTION]($h, "Content-Type: application/json\r\n");
    $options[CURLOPT_WRITEFUNCTION]($h, '{"ok":true}');
    return true;
}
function curl_getinfo(object $h, int $option): int { return 200; }
function curl_close(object $h): void { ++$GLOBALS['closes']; }
function ck(bool $condition, string $label): void {
    if (!$condition) { throw new RuntimeException($label); }
}
function reset_run(string $mode): void {
    $GLOBALS['mode'] = $mode;
    $GLOBALS['options'] = [];
    $GLOBALS['option'] = null;
    $GLOBALS['execs'] = 0;
    $GLOBALS['closes'] = 0;
    $GLOBALS['inits'] = 0;
    $GLOBALS['url'] = null;
}
$config = tempnam(sys_get_temp_dir(), 'c1-offline-');
if ($config === false) { throw new RuntimeException('Cannot create fixture'); }
try {
    $write = static function (array $settings) use ($config): void {
        file_put_contents($config, json_encode($settings, JSON_THROW_ON_ERROR));
    };
    $valid = [
        'proxy' => 'https://bakata-commerce-proxy:8443',
        'credential' => 'wordpress:synthetic-only',
        'proxy_ca' => $config,
        'provider_ca' => $config,
    ];
    $write($valid);
    define('BAKATA_COMMERCE_PROXY_CONFIG', $config);

    // Four counted transport fault modes. Every mode also proves that the
    // vendor's sslverify=false / redirection=5 cannot change the pinned TLS,
    // redirect or no-bypass options, and that a failure never opens a second
    // (direct) attempt. Certificate expiry, a wrong CA and a hostname mismatch
    // are rejected by libcurl from exactly these trust stores and the
    // VERIFYHOST=2 settings; the harness cannot forge a TLS handshake offline.
    $cases = 0;
    foreach (['array-false', 'post-false', 'throw', 'transport-false'] as $mode) {
        reset_run($mode);
        $response = CatalogProxy::request(false, [
            'method' => 'POST', 'body' => '{"sku":"fixture"}', 'sslverify' => false,
            'redirection' => 5, 'user-agent' => 'WordPress/fixture; https://store.example',
            'headers' => [
                'Content-Type' => 'application/json',
                'Accept' => 'application/json',
                'dropi-integration-key' => 'synthetic-only',
            ],
        ], 'https://api.dropi.co/integrations/products/index');
        ck($response instanceof WP_Error && $response->code === 'commerce_proxy_transport', $mode . ': wrong result');
        ck(!str_contains($response->message, 'synthetic-sensitive-error'), $mode . ': leaked exception');
        ck($GLOBALS['execs'] === ($mode === 'transport-false' ? 1 : 0), $mode . ': unexpected execution');
        ck($GLOBALS['closes'] === 1, $mode . ': handle not closed');
        ck($GLOBALS['inits'] === 1, $mode . ': direct fallback attempted');
        $options = $GLOBALS['options'];
        ck($options[CURLOPT_SSL_VERIFYPEER] === true && $options[CURLOPT_SSL_VERIFYHOST] === 2, $mode . ': origin TLS weakened');
        ck($options[CURLOPT_PROXY_SSL_VERIFYPEER] === true && $options[CURLOPT_PROXY_SSL_VERIFYHOST] === 2, $mode . ': proxy TLS weakened');
        ck($options[CURLOPT_CAINFO] === $config && $options[CURLOPT_PROXY_CAINFO] === $config, $mode . ': trust store swapped');
        ck($options[CURLOPT_FOLLOWLOCATION] === false && $options[CURLOPT_MAXREDIRS] === 0 && $options[CURLOPT_NOPROXY] === '', $mode . ': redirect/bypass');
        ck($options[CURLOPT_PROXY] === 'https://bakata-commerce-proxy:8443' && $options[CURLOPT_PROXYTYPE] === CURLPROXY_HTTPS, $mode . ': proxy changed');
        ck($options[CURLOPT_CUSTOMREQUEST] === 'POST', $mode . ': method lost');
        ck(in_array('dropi-integration-key: synthetic-only', $options[CURLOPT_HTTPHEADER], true), $mode . ': provider header lost');
        ck($options[CURLOPT_USERAGENT] === 'WordPress/fixture; https://store.example', $mode . ': original user-agent not preserved');
        ck($options[CURLOPT_HTTP_VERSION] === CURL_HTTP_VERSION_1_1 && $options[CURLOPT_ENCODING] === '', $mode . ': Requests transport parity lost');
        if ($mode === 'transport-false') {
            ck($GLOBALS['option'][0] === CURLOPT_POSTFIELDS && $GLOBALS['option'][1] === '{"sku":"fixture"}', $mode . ': POST body lost');
        }
        ++$cases;
    }

    $denied = static function (array $args, string $url, string $label): void {
        reset_run('transport-false');
        $response = CatalogProxy::request(false, $args, $url);
        ck($response instanceof WP_Error && $response->code === 'commerce_proxy_denied', $label . ': not denied');
        ck($GLOBALS['inits'] === 0, $label . ': transport attempted');
    };
    // Provider mutations and unreviewed reads stay closed.
    $denied(['method' => 'PUT', 'body' => '{"store":1}', 'headers' => ['Content-Type' => 'application/json']],
        'https://api.dropi.co/integrations/importlist/importstore/1', 'dropi import mutation');
    $denied(['method' => 'POST', 'body' => '{}'], 'https://api.dropi.co/integrations/orders/myorders', 'dropi order mutation');
    $denied(['method' => 'POST', 'body' => '{}'], 'https://api.dropi.co/integrations/products/99', 'dropi product mutation');
    $denied(['method' => 'GET'], 'https://api.dropi.co/integrations/warehouses/', 'dropi warehouses pending validation');
    $denied(['method' => 'POST', 'body' => '{}'], 'https://api.mercadopago.com/v1/payments', 'mercado pago payment');
    $denied(['method' => 'GET'], 'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=APP_USR-x',
        'mercado pago short public key');
    $denied(['method' => 'GET'], 'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=APP_USR-abcdefgh&extra=1',
        'mercado pago extra parameter');
    $denied(['method' => 'GET', 'headers' => ['dropi-integration-key' => 'synthetic-only']],
        'https://api.mercadopago.com/users/me', 'dropi header on mercado pago');
    $denied(['method' => 'POST', 'body' => '{}', 'headers' => ['Authorization' => 'Bearer synthetic']],
        'https://api.dropi.co/integrations/products/index', 'mercado pago header on dropi');
    $denied(['method' => 'GET'], 'https://api.dropi.co./integrations/categories/', 'trailing-dot provider alias');
    $denied(['method' => 'GET'], 'https://API.DROPI.CO/integrations/categories/', 'uppercase provider host');
    $denied(['method' => 'GET', 'body' => '{"x":1}'], 'https://api.dropi.co/integrations/categories/', 'GET body');
    $denied(['method' => 'POST', 'body' => str_repeat('x', 65537)],
        'https://api.dropi.co/integrations/products/index', 'oversized body');
    $GLOBALS['can'] = false;
    $denied(['method' => 'GET'], 'https://api.dropi.co/integrations/categories/', 'missing capability');
    $GLOBALS['can'] = true;

    // Mercado Pago reviewed reads use the same dual trust stores.
    reset_run('transport-false');
    $mp = CatalogProxy::request(false, [
        'method' => 'GET', 'sslverify' => false, 'redirection' => 5,
        'headers' => ['Authorization' => 'Bearer synthetic', 'Accept' => 'application/json'],
        'user-agent' => 'WordPress/fixture; https://store.example',
    ], 'https://api.mercadopago.com/users/me');
    ck($mp instanceof WP_Error && $mp->code === 'commerce_proxy_transport', 'mp probe transport result');
    ck($GLOBALS['execs'] === 1 && $GLOBALS['inits'] === 1, 'mp probe fallback');
    ck($GLOBALS['options'][CURLOPT_CAINFO] === $config && $GLOBALS['options'][CURLOPT_PROXY_CAINFO] === $config,
        'mp trust stores');
    ck($GLOBALS['options'][CURLOPT_SSL_VERIFYPEER] === true && $GLOBALS['options'][CURLOPT_PROXY_SSL_VERIFYPEER] === true,
        'mp TLS verification');
    ck($GLOBALS['options'][CURLOPT_CUSTOMREQUEST] === 'GET', 'mp method lost');
    ck(!isset($GLOBALS['options'][CURLOPT_POSTFIELDS]), 'mp GET body attached');
    ck(in_array('Authorization: Bearer synthetic', $GLOBALS['options'][CURLOPT_HTTPHEADER], true), 'mp auth header lost');

    reset_run('transport-false');
    $mpCredential = CatalogProxy::request(false, ['method' => 'GET'],
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=APP_USR-abcdefgh');
    ck($mpCredential instanceof WP_Error && $mpCredential->code === 'commerce_proxy_transport', 'mp credentials transport result');
    ck($GLOBALS['execs'] === 1 && $GLOBALS['inits'] === 1, 'mp credentials fallback');

    // PUT carries the same bounded body as POST. The policy denies every PUT today,
    // so the private transport is exercised directly to prove the option wiring.
    reset_run('transport-false');
    $transport = new ReflectionMethod(CatalogProxy::class, 'transport');
    $transport->setAccessible(true);
    $put = $transport->invoke(null, $valid,
        'https://api.dropi.co/integrations/importlist/importstore/1', 'PUT',
        ['Content-Type: application/json'], '{"store":1}', 'WordPress/fixture');
    ck($put instanceof WP_Error && $put->code === 'commerce_proxy_transport', 'put transport result');
    ck($GLOBALS['options'][CURLOPT_CUSTOMREQUEST] === 'PUT', 'put method lost');
    ck($GLOBALS['option'][0] === CURLOPT_POSTFIELDS && $GLOBALS['option'][1] === '{"store":1}', 'put body lost');

    // Successful transport returns a bounded WordPress-compatible response.
    reset_run('success');
    $ok = CatalogProxy::request(false, ['method' => 'GET'], 'https://api.dropi.co/integrations/categories/');
    ck(is_array($ok) && $ok['response'] === ['code' => 200, 'message' => 'OK'], 'wp response status');
    ck($ok['body'] === '{"ok":true}' && $ok['headers']['content-type'] === 'application/json', 'wp response payload');
    ck($ok['cookies'] === [] && $ok['filename'] === null, 'wp response identity');

    // Configuration failures deny before any transport.
    foreach ([
        'missing credential' => ['credential' => null],
        'unprefixed credential' => ['credential' => 'synthetic'],
        'wrong proxy' => ['proxy' => 'https://direct.invalid:8443'],
        'missing proxy ca' => ['proxy_ca' => $config . '.missing'],
        'missing provider ca' => ['provider_ca' => $config . '.missing'],
    ] as $label => $change) {
        $variant = $valid;
        foreach ($change as $key => $value) {
            if ($value === null) {
                unset($variant[$key]);
            } else {
                $variant[$key] = $value;
            }
        }
        $write($variant);
        reset_run('transport-false');
        $response = CatalogProxy::request(false, ['method' => 'GET'],
            'https://api.dropi.co/integrations/categories/');
        ck($response instanceof WP_Error && $response->code === 'commerce_proxy_denied', $label . ': not denied');
        ck($GLOBALS['inits'] === 0, $label . ': transport attempted');
    }
    $write($valid);

    echo json_encode(['status' => 'PASS', 'fault_cases' => $cases, 'network' => false]) . "\n";
} finally {
    unlink($config);
}

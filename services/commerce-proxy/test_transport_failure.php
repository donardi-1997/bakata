<?php
// Standalone fault injection. Run with php -n; no actual network or WordPress.
declare(strict_types=1);

namespace Bakata\Core\Commerce {
function curl_init(string $url): object {
    ++$GLOBALS['inits'];
    $GLOBALS['last_url'] = $url;
    return new \stdClass();
}
function curl_setopt_array(object $h, array $options): bool {
    $GLOBALS['options'] = $options;
    if ($GLOBALS['mode'] === 'throw') {
        throw new \RuntimeException('synthetic-sensitive-error');
    }
    return $GLOBALS['mode'] !== 'array-false';
}
function curl_setopt(object $h, int $option, mixed $value): bool {
    $GLOBALS['option'] = [$option, $value];
    return $GLOBALS['mode'] !== 'post-false';
}
function curl_exec(object $h): bool {
    ++$GLOBALS['execs'];
    $options = $GLOBALS['options'];
    if ($GLOBALS['mode'] === 'success') {
        $options[CURLOPT_HEADERFUNCTION]($h, "HTTP/1.1 200 OK\r\n");
        $options[CURLOPT_HEADERFUNCTION]($h, "Content-Type: application/json\r\n");
        $options[CURLOPT_WRITEFUNCTION]($h, '{"ok":true}');
        return true;
    }
    if ($GLOBALS['mode'] === 'body-overflow') {
        $write = $options[CURLOPT_WRITEFUNCTION];
        $write($h, str_repeat('x', 524288));
        $GLOBALS['overflow'] = $write($h, 'y');
        return false;
    }
    if ($GLOBALS['mode'] === 'header-overflow') {
        $header = $options[CURLOPT_HEADERFUNCTION];
        $GLOBALS['overflow'] = $header($h, str_repeat('x', 65537) . "\r\n");
        return false;
    }
    if ($GLOBALS['mode'] === 'status-zero') {
        return true;
    }
    return false; // No socket is ever opened in this harness.
}
function curl_getinfo(object $h, int $option): int { return $GLOBALS['status'] ?? 200; }
function curl_close(object $h): void { ++$GLOBALS['closes']; }
}

namespace {
require dirname(__DIR__, 2) . '/wp-content/plugins/bakata-core/src/Commerce/CatalogProxy.php';
use Bakata\Core\Commerce\CatalogProxy;
foreach (explode(' ', 'CURLPROXY_HTTPS CURLAUTH_BASIC CURLPROTO_HTTPS CURLINFO_RESPONSE_CODE CURLOPT_PROXY CURLOPT_PROXYTYPE CURLOPT_PROXYAUTH CURLOPT_PROXYUSERPWD CURLOPT_NOPROXY CURLOPT_PROXY_SSL_VERIFYPEER CURLOPT_PROXY_SSL_VERIFYHOST CURLOPT_PROXY_CAINFO CURLOPT_SSL_VERIFYPEER CURLOPT_SSL_VERIFYHOST CURLOPT_CAINFO CURLOPT_PROTOCOLS CURLOPT_REDIR_PROTOCOLS CURLOPT_FOLLOWLOCATION CURLOPT_MAXREDIRS CURLOPT_CONNECTTIMEOUT CURLOPT_TIMEOUT CURLOPT_CUSTOMREQUEST CURLOPT_HTTPHEADER CURLOPT_SUPPRESS_CONNECT_HEADERS CURLOPT_WRITEFUNCTION CURLOPT_HEADERFUNCTION CURLOPT_POSTFIELDS CURLOPT_USERAGENT CURLOPT_HTTP_VERSION CURL_HTTP_VERSION_1_1 CURLOPT_ENCODING CURLOPT_SSLVERSION CURLOPT_PROXY_SSLVERSION CURL_SSLVERSION_TLSv1_2') as $i => $name) {
    if (!defined($name)) {
        define($name, $i + 1);
    }
}
class WP_Error {
    public function __construct(public string $code, public string $message = '') {}
}
function current_user_can(string $cap): bool {
    return $cap === 'manage_woocommerce' && ($GLOBALS['can'] ?? true);
}
function get_status_header_desc(int $status): string { return $status === 200 ? 'OK' : 'Unknown'; }
function get_bloginfo(string $key): string { return 'fixture'; }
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
    $GLOBALS['last_url'] = null;
    $GLOBALS['status'] = 200;
    $GLOBALS['overflow'] = null;
}
$config = tempnam(sys_get_temp_dir(), 'c1-offline-');
$ca = tempnam(sys_get_temp_dir(), 'c1-ca-');
$spare = tempnam(sys_get_temp_dir(), 'c1-spare-');
if ($config === false || $ca === false || $spare === false) {
    throw new RuntimeException('Cannot create fixture');
}
try {
    $pem = static fn (string $label = 'fixture'): string =>
        "-----BEGIN CERTIFICATE-----\n" . chunk_split(base64_encode($label), 64, "\n")
        . "-----END CERTIFICATE-----\n";
    file_put_contents($ca, $pem('proxy-and-provider-ca'));
    $write = static function (array $settings) use ($config): void {
        file_put_contents($config, json_encode($settings, JSON_THROW_ON_ERROR));
    };
    $valid = [
        'proxy' => 'https://bakata-commerce-proxy:8443',
        'credential' => 'wordpress:synthetic-only',
        'proxy_ca' => $ca,
        'provider_ca' => $ca,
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
        ck($options[CURLOPT_CAINFO] === $ca && $options[CURLOPT_PROXY_CAINFO] === $ca, $mode . ': trust store swapped');
        ck($options[CURLOPT_SSLVERSION] === CURL_SSLVERSION_TLSv1_2, $mode . ': TLS minimum missing');
        ck($options[CURLOPT_PROXY_SSLVERSION] === CURL_SSLVERSION_TLSv1_2, $mode . ': proxy TLS minimum missing');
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
    $transported = static function (array $args, string $url, string $label): void {
        reset_run('transport-false');
        $response = CatalogProxy::request(false, $args, $url);
        ck($response instanceof WP_Error && $response->code === 'commerce_proxy_transport', $label . ': transport not attempted');
        ck($GLOBALS['inits'] === 1 && $GLOBALS['execs'] === 1, $label . ': expected exactly one proxied attempt');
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
    $denied(['method' => 'GET'], 'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=APP_USR-abcdefgh&public_key=APP_USR-abcdefgh',
        'mercado pago duplicate parameter');
    $denied(['method' => 'GET'], 'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=app_usr-abcdefgh',
        'mercado pago lowercase prefix');
    $denied(['method' => 'GET'], 'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=APP_USR-abcdefgh#fragment',
        'mercado pago fragment');
    $denied(['method' => 'GET', 'headers' => ['dropi-integration-key' => 'synthetic-only']],
        'https://api.mercadopago.com/users/me', 'dropi header on mercado pago');
    $denied(['method' => 'POST', 'body' => '{}', 'headers' => ['Authorization' => 'Bearer synthetic']],
        'https://api.dropi.co/integrations/products/index', 'mercado pago header on dropi');
    $denied(['method' => 'GET'], 'https://api.dropi.co./integrations/categories/', 'trailing-dot provider alias');
    $denied(['method' => 'GET'], 'https://API.DROPI.CO/integrations/categories/', 'uppercase provider host');
    $GLOBALS['can'] = false;
    $denied(['method' => 'GET'], 'https://api.dropi.co/integrations/categories/', 'missing capability');
    $GLOBALS['can'] = true;

    // Header shape and exact per-provider allowlists.
    $denied(['method' => 'GET', 'headers' => "Accept: application/json"],
        'https://api.dropi.co/integrations/categories/', 'headers as string');
    $denied(['method' => 'GET', 'headers' => ['Accept: application/json']],
        'https://api.dropi.co/integrations/categories/', 'headers as list');
    $denied(['method' => 'GET', 'headers' => ['Accept' => ['application/json']]],
        'https://api.dropi.co/integrations/categories/', 'header value array');
    $denied(['method' => 'GET', 'headers' => ['Accept' => "application/json\r\nX-Evil: 1"]],
        'https://api.dropi.co/integrations/categories/', 'header CRLF injection');
    $denied(['method' => 'GET', 'headers' => ['Accept' => str_repeat('a', 8193)]],
        'https://api.dropi.co/integrations/categories/', 'oversized header value');
    foreach (['Cookie', 'Host', 'X-Forwarded-For'] as $forbidden) {
        $denied(['method' => 'GET', 'headers' => [$forbidden => 'synthetic']],
            'https://api.dropi.co/integrations/categories/', 'forbidden header ' . $forbidden);
    }
    $transported(['method' => 'GET', 'headers' => ['ACCEPT' => 'application/json']],
        'https://api.dropi.co/integrations/categories/', 'header name case');
    $transported(['method' => 'GET', 'headers' => ['Accept' => str_repeat('a', 8192)]],
        'https://api.dropi.co/integrations/categories/', 'header boundary');
    $transported(['method' => 'GET', 'headers' => ['Accept' => 123]],
        'https://api.dropi.co/integrations/categories/', 'scalar header value');

    // Body shape and bounds.
    $denied(['method' => 'GET', 'body' => '{"x":1}'], 'https://api.dropi.co/integrations/categories/', 'GET body');
    $denied(['method' => 'GET', 'body' => '{"x":1}'], 'https://api.mercadopago.com/users/me', 'GET body on mercado pago');
    $denied(['method' => 'POST', 'body' => ['x' => 1]], 'https://api.dropi.co/integrations/products/index', 'array body');
    $handle = fopen($config, 'rb');
    try {
        $denied(['method' => 'POST', 'body' => $handle], 'https://api.dropi.co/integrations/products/index', 'resource body');
    } finally {
        fclose($handle);
    }
    $denied(['method' => 'POST', 'body' => str_repeat('x', 65537)],
        'https://api.dropi.co/integrations/products/index', 'oversized body');
    $denied(['method' => 'PUT', 'body' => str_repeat('x', 65537)],
        'https://api.dropi.co/integrations/importlist/importstore/1', 'oversized PUT body');
    $transported(['method' => 'POST', 'body' => str_repeat('x', 65536)],
        'https://api.dropi.co/integrations/products/index', 'body boundary');

    // Method spelling and verbs.
    reset_run('transport-false');
    $lower = CatalogProxy::request(false, ['method' => 'get'], 'https://api.dropi.co/integrations/categories/');
    ck($lower instanceof WP_Error && $lower->code === 'commerce_proxy_transport', 'lowercase method not normalized');
    ck($GLOBALS['options'][CURLOPT_CUSTOMREQUEST] === 'GET', 'lowercase method not preserved as GET');
    foreach (['GET ', "GET\r\n", 'HEAD', 'DELETE', 'PATCH'] as $method) {
        $denied(['method' => $method], 'https://api.dropi.co/integrations/categories/', 'method ' . json_encode($method));
    }

    // Malformed/aliased URLs: exact policy rejects them and the guard denies
    // provider-lookalike authorities instead of handing them to a transport
    // that would normalize them (libcurl turns https:/host into https://host).
    $sentinel = new stdClass();
    reset_run('transport-false');
    ck(CatalogProxy::request($sentinel, [], 'https://example.invalid/') === $sentinel,
        'unrelated URL decision changed');
    reset_run('transport-false');
    ck(CatalogProxy::request($sentinel, [], 'https://API.EXAMPLE.INVALID/') === $sentinel,
        'unrelated uppercase URL decision changed');
    foreach ([
        'https:/api.dropi.co/integrations/categories/',
        'https://api.dropi.co:99999/integrations/categories/',
        'https://api．dropi.co/integrations/categories/',
        "https://api\u{2024}dropi\u{2024}co/integrations/categories/",
        "https://api\u{FE52}dropi\u{FE52}co/integrations/categories/",
        'https://ＡＰＩ．ＤＲＯＰＩ．ＣＯ/integrations/categories/',
        'https://api%2edropi.co/integrations/categories/',
        'https://api%09.dropi.co/integrations/categories/',
        'https:\\api.dropi.co/integrations/categories/',
        'https://api.dropi.co\\@evil.invalid/integrations/categories/',
        'https:// api.dropi.co/integrations/categories/',
        "https://\tapi.dropi.co/integrations/categories/",
        'https://api.dropi.co:443:443/integrations/categories/',
    ] as $url) {
        ck(CatalogProxy::allowed($url, 'GET') === false, 'URL policy accepted ' . json_encode($url));
        reset_run('transport-false');
        $decision = CatalogProxy::request($sentinel, [], $url);
        ck($decision instanceof WP_Error && $decision->code === 'commerce_proxy_denied',
            'provider-lookalike not denied ' . json_encode($url));
        ck($GLOBALS['inits'] === 0, 'transport attempted for provider-lookalike URL');
    }
    foreach ([
        'https://münchen.example/',
        'https://api.dropi.co.evil.invalid/',
        'https://notapi.dropi.co/',
    ] as $url) {
        reset_run('transport-false');
        ck(CatalogProxy::request($sentinel, [], $url) === $sentinel,
            'legitimate foreign URL decision changed ' . json_encode($url));
    }
    $denied(['method' => 'GET'], "https://api.dropi.co/integrations/categories/\r\nX: y", 'CRLF URL');

    // Mercado Pago reviewed reads use the same dual trust stores.
    reset_run('transport-false');
    $mp = CatalogProxy::request(false, [
        'method' => 'GET', 'sslverify' => false, 'redirection' => 5,
        'headers' => ['Authorization' => 'Bearer synthetic', 'Accept' => 'application/json'],
        'user-agent' => 'WordPress/fixture; https://store.example',
    ], 'https://api.mercadopago.com/users/me');
    ck($mp instanceof WP_Error && $mp->code === 'commerce_proxy_transport', 'mp probe transport result');
    ck($GLOBALS['execs'] === 1 && $GLOBALS['inits'] === 1, 'mp probe fallback');
    ck($GLOBALS['options'][CURLOPT_CAINFO] === $ca && $GLOBALS['options'][CURLOPT_PROXY_CAINFO] === $ca,
        'mp trust stores');
    ck($GLOBALS['options'][CURLOPT_SSL_VERIFYPEER] === true && $GLOBALS['options'][CURLOPT_PROXY_SSL_VERIFYPEER] === true,
        'mp TLS verification');
    ck($GLOBALS['options'][CURLOPT_SSLVERSION] === CURL_SSLVERSION_TLSv1_2, 'mp TLS minimum');
    ck($GLOBALS['options'][CURLOPT_PROXY_SSLVERSION] === CURL_SSLVERSION_TLSv1_2, 'mp proxy TLS minimum');
    ck($GLOBALS['options'][CURLOPT_CUSTOMREQUEST] === 'GET', 'mp method lost');
    ck(!isset($GLOBALS['options'][CURLOPT_POSTFIELDS]), 'mp GET body attached');
    ck($GLOBALS['options'][CURLOPT_HTTPHEADER] === ['Authorization: Bearer synthetic', 'Accept: application/json'],
        'mp headers not exact');
    $transported(['method' => 'GET'],
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=TEST-abcdefgh',
        'mp TEST public key');
    $transported(['method' => 'GET'],
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=APP_USR-' . str_repeat('a', 256),
        'mp maximum public key');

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

    // Response bounds and unusable status.
    reset_run('body-overflow');
    $bodyLimit = CatalogProxy::request(false, ['method' => 'GET'], 'https://api.dropi.co/integrations/categories/');
    ck($bodyLimit instanceof WP_Error && $bodyLimit->code === 'commerce_proxy_transport', 'body overflow result');
    ck($GLOBALS['overflow'] === 0, 'body overflow callback did not stop');
    reset_run('header-overflow');
    $headerLimit = CatalogProxy::request(false, ['method' => 'GET'], 'https://api.dropi.co/integrations/categories/');
    ck($headerLimit instanceof WP_Error && $headerLimit->code === 'commerce_proxy_transport', 'header overflow result');
    ck($GLOBALS['overflow'] === 0, 'header overflow callback did not stop');
    reset_run('status-zero');
    $GLOBALS['status'] = 0;
    $zero = CatalogProxy::request(false, ['method' => 'GET'], 'https://api.dropi.co/integrations/categories/');
    ck($zero instanceof WP_Error && $zero->code === 'commerce_proxy_transport', 'status < 100 accepted');

    // Successful transport returns a bounded WordPress-compatible response.
    reset_run('success');
    $ok = CatalogProxy::request(false, ['method' => 'GET'], 'https://api.dropi.co/integrations/categories/');
    ck(is_array($ok) && $ok['response'] === ['code' => 200, 'message' => 'OK'], 'wp response status');
    ck($ok['body'] === '{"ok":true}' && $ok['headers']['content-type'] === 'application/json', 'wp response payload');
    ck($ok['cookies'] === [] && $ok['filename'] === null, 'wp response identity');

    // User-Agent stays the caller's, but is bounded and printable.
    foreach (['' => 'empty user-agent', "WordPress/\x01" => 'control user-agent',
              str_repeat('a', 513) => 'oversized user-agent'] as $agent => $label) {
        $denied(['method' => 'GET', 'user-agent' => $agent],
            'https://api.dropi.co/integrations/categories/', $label);
    }
    $transported(['method' => 'GET', 'user-agent' => str_repeat('a', 512)],
        'https://api.dropi.co/integrations/categories/', 'user-agent boundary');

    // Configuration failures deny before any transport.
    foreach ([
        'missing credential' => ['credential' => null],
        'empty credential' => ['credential' => 'wordpress:'],
        'credential control char' => ['credential' => "wordpress:bad\nvalue"],
        'unprefixed credential' => ['credential' => 'synthetic'],
        'wrong proxy' => ['proxy' => 'https://direct.invalid:8443'],
        'missing proxy ca' => ['proxy_ca' => $ca . '.missing'],
        'missing provider ca' => ['provider_ca' => $ca . '.missing'],
        'directory proxy ca' => ['proxy_ca' => dirname($ca)],
        'non-PEM proxy ca' => ['proxy_ca' => $config],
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
    foreach ([
        "-----BEGIN CERTIFICATE-----\nZml4dHVyZQ==\n" => 'truncated provider ca',
        "-----BEGIN CERTIFICATE-----\n!!!\n-----END CERTIFICATE-----\n" => 'invalid provider ca',
        '' => 'empty provider ca',
    ] as $contents => $label) {
        file_put_contents($spare, $contents);
        $write(['provider_ca' => $spare] + $valid);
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
    unlink($ca);
    unlink($spare);
}
}

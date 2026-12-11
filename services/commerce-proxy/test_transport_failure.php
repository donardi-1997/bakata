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
function current_user_can(string $cap): bool { return $cap === 'manage_woocommerce'; }
function curl_init(string $url): object { return new stdClass(); }
function curl_setopt_array(object $h, array $options): bool {
    $GLOBALS['options'] = $options;
    if ($GLOBALS['mode'] === 'throw') {
        throw new RuntimeException('synthetic-sensitive-error');
    }
    return $GLOBALS['mode'] !== 'array-false';
}
function curl_setopt(object $h, int $option, mixed $value): bool {
    return $GLOBALS['mode'] !== 'post-false';
}
function curl_exec(object $h): bool {
    ++$GLOBALS['execs'];
    return false; // No socket is ever opened in this harness.
}
function curl_close(object $h): void { ++$GLOBALS['closes']; }
function ck(bool $condition, string $label): void {
    if (!$condition) { throw new RuntimeException($label); }
}
$config = tempnam(sys_get_temp_dir(), 'c1-offline-');
if ($config === false) { throw new RuntimeException('Cannot create fixture'); }
try {
    file_put_contents($config, json_encode([
        'proxy' => 'https://bakata-commerce-proxy:8443',
        'credential' => 'wordpress:synthetic-only',
        'proxy_ca' => $config,
        'provider_ca' => $config,
    ], JSON_THROW_ON_ERROR));
    define('BAKATA_COMMERCE_PROXY_CONFIG', $config);
    $cases = 0;
    foreach (['array-false', 'post-false', 'throw', 'transport-false'] as $mode) {
        $execs = $closes = 0;
        $options = [];
        $response = CatalogProxy::request(false, [
            'method' => 'POST', 'body' => '{}', 'sslverify' => false,
            'redirection' => 5, 'user-agent' => 'WordPress/fixture; https://store.example',
        ], 'https://api.dropi.co/integrations/products/index');
        ck($response instanceof WP_Error && $response->code === 'commerce_proxy_transport', $mode . ': wrong result');
        ck(!str_contains($response->message, 'synthetic-sensitive-error'), $mode . ': leaked exception');
        ck($execs === ($mode === 'transport-false' ? 1 : 0), $mode . ': unexpected execution');
        ck($closes === 1, $mode . ': handle not closed');
        ck($options[CURLOPT_SSL_VERIFYPEER] === true && $options[CURLOPT_SSL_VERIFYHOST] === 2, $mode . ': origin TLS weakened');
        ck($options[CURLOPT_PROXY_SSL_VERIFYPEER] === true && $options[CURLOPT_PROXY_SSL_VERIFYHOST] === 2, $mode . ': proxy TLS weakened');
        ck($options[CURLOPT_FOLLOWLOCATION] === false && $options[CURLOPT_MAXREDIRS] === 0 && $options[CURLOPT_NOPROXY] === '', $mode . ': redirect/bypass');
        ck($options[CURLOPT_USERAGENT] === 'WordPress/fixture; https://store.example', 'original user-agent not preserved');
        ck($options[CURLOPT_HTTP_VERSION] === CURL_HTTP_VERSION_1_1 && $options[CURLOPT_ENCODING] === '', 'Requests transport parity lost');
        ++$cases;
    }
    echo json_encode(['status' => 'PASS', 'fault_cases' => $cases, 'network' => false]) . "\n";
} finally {
    unlink($config);
}

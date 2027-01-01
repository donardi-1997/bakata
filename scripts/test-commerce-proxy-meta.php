<?php
// Offline contract: the WhatsApp Graph calls of the configured phone number and
// account go through the commerce proxy, also without a logged-in user
// (WP-Cron); everything else on Meta stays denied. No socket is opened.
declare(strict_types=1);

namespace Bakata\Core\Commerce {
    function curl_init(string $url) { ++$GLOBALS['inits']; $GLOBALS['last'] = $url; return new \stdClass(); }
    function curl_setopt_array($h, array $o): bool { $GLOBALS['opts'] = $o; return true; }
    function curl_setopt($h, int $k, $v): bool { $GLOBALS['opts'][$k] = $v; return true; }
    function curl_exec($h) {
        // $GLOBALS['offer']: bytes the server tries to send; $GLOBALS['broken']: the connection fails.
        $data = isset($GLOBALS['offer']) ? str_repeat('a', $GLOBALS['offer']) : '{"messages":[{"id":"wamid.x"}]}';
        $taken = ($GLOBALS['opts'][CURLOPT_WRITEFUNCTION])($h, $data);
        return !isset($GLOBALS['broken']) && $taken === strlen($data);
    }
    function curl_getinfo($h, ?int $o = null) { return 200; }
    function curl_errno($h): int { return 0; }
    function curl_close($h): void {}
}

namespace Bakata\Core\WhatsApp {
    // php -n has no mbstring everywhere; the settings only trim short texts.
    function mb_substr(string $s, int $start, ?int $length = null): string { return substr($s, $start, $length); }
    function mb_strlen(string $s): int { return strlen($s); }
}

namespace {
require dirname(__DIR__) . '/wp-content/plugins/bakata-core/src/Commerce/CatalogProxy.php';
use Bakata\Core\Commerce\CatalogProxy;

foreach (explode(' ', 'CURLPROXY_HTTPS CURLAUTH_BASIC CURLPROTO_HTTPS CURLINFO_RESPONSE_CODE CURLOPT_PROXY CURLOPT_PROXYTYPE CURLOPT_PROXYAUTH CURLOPT_PROXYUSERPWD CURLOPT_NOPROXY CURLOPT_PROXY_SSL_VERIFYPEER CURLOPT_PROXY_SSL_VERIFYHOST CURLOPT_PROXY_CAINFO CURLOPT_SSL_VERIFYPEER CURLOPT_SSL_VERIFYHOST CURLOPT_CAINFO CURLOPT_PROTOCOLS CURLOPT_REDIR_PROTOCOLS CURLOPT_FOLLOWLOCATION CURLOPT_MAXREDIRS CURLOPT_CONNECTTIMEOUT CURLOPT_TIMEOUT CURLOPT_CUSTOMREQUEST CURLOPT_HTTPHEADER CURLOPT_SUPPRESS_CONNECT_HEADERS CURLOPT_WRITEFUNCTION CURLOPT_HEADERFUNCTION CURLOPT_POSTFIELDS CURLOPT_USERAGENT CURLOPT_HTTP_VERSION CURL_HTTP_VERSION_1_1 CURLOPT_ENCODING CURLOPT_SSLVERSION CURLOPT_PROXY_SSLVERSION CURL_SSLVERSION_TLSv1_2 CURLINFO_SIZE_DOWNLOAD CURLINFO_TOTAL_TIME') as $i => $name) {
    if (!defined($name)) { define($name, $i + 1); }
}
class WP_Error { public function __construct(public string $code, public string $message = '') {} }
function current_user_can(string $cap): bool { return false; }
function get_status_header_desc(int $s): string { return 'OK'; }
function get_bloginfo(string $k): string { return 'fixture'; }
function get_option(string $k, $default = false) { return $k === 'bakata_bcc_settings' ? $GLOBALS['settings'] : $default; }
function ck(bool $c, string $label): void { if (!$c) { throw new RuntimeException($label); } }

$dir = sys_get_temp_dir() . DIRECTORY_SEPARATOR . 'bakata-meta-' . bin2hex(random_bytes(6));
mkdir($dir);
ini_set('error_log', $dir . '/log');
file_put_contents($dir . '/ca.pem', "-----BEGIN CERTIFICATE-----\nQUJD\n-----END CERTIFICATE-----\n");
file_put_contents($dir . '/config.json', json_encode([
    'proxy' => 'https://bakata-commerce-proxy:8443', 'credential' => 'wordpress:synthetic',
    'proxy_ca' => $dir . '/ca.pem', 'provider_ca' => $dir . '/ca.pem',
]));
define('BAKATA_COMMERCE_PROXY_CONFIG', $dir . '/config.json');

$G = 'https://graph.facebook.com';
$headers = ['Authorization' => 'Bearer synthetic', 'Content-Type' => 'application/json'];
$run = static function (string $method, string $url, array $h, string $body) {
    $GLOBALS['inits'] = 0;
    return CatalogProxy::request(false, ['method' => $method, 'headers' => $h, 'body' => $body], $url);
};
$denied = static function (string $method, string $url, ?array $h = null, string $label = '') use ($run, $headers) {
    $result = $run($method, $url, $h ?? $headers, $method === 'GET' ? '' : '{}');
    ck($result instanceof WP_Error && $result->code === 'commerce_proxy_denied' && $GLOBALS['inits'] === 0,
        "expected denial: $method $url $label");
};
$send = "$G/v24.0/11111/messages";

// Without the plugin's WhatsApp settings class nothing on Meta is reachable.
$GLOBALS['settings'] = [];
$denied('POST', $send, null, 'without settings class');
require dirname(__DIR__) . '/wp-content/plugins/bakata-core/src/WhatsApp/Config.php';
$denied('POST', "$G/v24.0//messages", null, 'without ids');
$GLOBALS['settings'] = ['phone_number_id' => '11111', 'waba_id' => '22222'];

$fields = 'fields=name,language,status,category,components,quality_score,id';
$allowed = [['POST', $send], ['GET', "$G/v24.0/11111?fields=whatsapp_business_manager_messaging_limit"],
    ['GET', "$G/v24.0/22222/message_templates?limit=1&$fields"],
    ['GET', "$G/v24.0/22222/message_templates?limit=250&$fields"]];
foreach ($allowed as [$method, $url]) {
    $result = $run($method, $url, $headers, $method === 'POST' ? '{}' : '');
    ck(is_array($result) && $result['response']['code'] === 200 && $GLOBALS['inits'] === 1, "expected response: $method $url");
    ck($GLOBALS['last'] === $url && $GLOBALS['opts'][CURLOPT_PROXY] === 'https://bakata-commerce-proxy:8443'
        && $GLOBALS['opts'][CURLOPT_PROXYTYPE] === CURLPROXY_HTTPS, "not through the commerce proxy: $url");
}
$o = $GLOBALS['opts'];
ck($o[CURLOPT_SSL_VERIFYPEER] === true && $o[CURLOPT_SSL_VERIFYHOST] === 2
    && $o[CURLOPT_PROXY_SSL_VERIFYPEER] === true && $o[CURLOPT_FOLLOWLOCATION] === false, 'transport options weakened');

foreach ([['POST', "$G/v24.0/99999/messages"], ['POST', "$G/v23.0/11111/messages"], ['POST', "$send?x=1"],
    ['GET', $send], ['DELETE', $send], ['POST', "$G/v24.0/22222/message_templates"],
    ['GET', "$G/v24.0/99999/message_templates?limit=1&$fields"],
    ['GET', "$G/v24.0/22222/message_templates?limit=251&$fields"],
    ['GET', "$G/v24.0/22222/message_templates?limit=1&$fields&after=x"],
    ['GET', "$G/v24.0/11111"], ['GET', "$G/v24.0/11111?fields=access_token"], ['GET', "$G/v24.0/1234567890"],
    ['GET', "$G/me"], ['POST', "$G/v24.0/11111/messages/../register"], ['POST', "$G./v24.0/11111/messages"],
    ['POST', 'https://graph.facebook.com:8443/v24.0/11111/messages'], ['POST', 'http://graph.facebook.com/v24.0/11111/messages'],
    ['POST', 'https://u@graph.facebook.com/v24.0/11111/messages'], ['POST', 'https:/graph.facebook.com/v24.0/11111/messages']]
    as [$method, $url]) {
    $denied($method, $url);
}
$denied('POST', $send, $headers + ['Cookie' => 'a=b'], 'cookie');
$denied('POST', $send, $headers + ['x-platform-id' => 'p'], 'foreign header');
// An earlier guard's refusal is kept, and unrelated hosts are not touched.
$guard = new WP_Error('earlier');
ck(CatalogProxy::request($guard, ['method' => 'POST'], $send) === $guard, 'earlier denial replaced');
ck(CatalogProxy::request(false, ['method' => 'GET'], 'https://example.invalid/') === false, 'unrelated host intercepted');
// The new provider gives anonymous visitors no other provider's routes.
$denied('GET', 'https://api.dropi.co/integrations/categories/', ['Accept' => 'application/json']);
// Incoming media: one metadata route on Graph and the exact media host.
$M = 'https://lookaside.fbsbx.com';
$file = "$M/whatsapp_business/attachments/?mid=123456&ext=1700000000&hash=abc";
$bearer = ['Authorization' => 'Bearer synthetic'];
$meta = "$G/v24.0/99887766?phone_number_id=11111";
ck(is_array($run('GET', $meta, $headers, '')) && $GLOBALS['inits'] === 1, 'media metadata route');
ck($GLOBALS['opts'][CURLOPT_TIMEOUT] === 20, 'metadata keeps the ordinary timeout');
ck(is_array($run('GET', $file, $bearer, '')) && $GLOBALS['inits'] === 1 && $GLOBALS['last'] === $file, 'media host without a user');
$o = $GLOBALS['opts'];
ck($o[CURLOPT_PROXY] === 'https://bakata-commerce-proxy:8443' && $o[CURLOPT_FOLLOWLOCATION] === false && $o[CURLOPT_MAXREDIRS] === 0
    && $o[CURLOPT_SSL_VERIFYPEER] === true && $o[CURLOPT_TIMEOUT] === 30, 'media transport options');
// The media cap is 16 MB, and only there.
$write = $o[CURLOPT_WRITEFUNCTION];
ck($write(null, str_repeat('a', 16 * 1024 * 1024 - 100)) > 0 && $write(null, str_repeat('a', 1000)) === 0, 'media response cap');
$run('GET', $meta, $headers, '');
ck($GLOBALS['opts'][CURLOPT_WRITEFUNCTION](null, str_repeat('a', 600000)) === 0, 'metadata keeps the 512 KiB cap');
foreach (["$G/v24.0/99887766", "$G/v24.0/99887766?phone_number_id=99999", "$meta&x=1", "$G/v23.0/99887766?phone_number_id=11111",
    "$G/v24.0/abc?phone_number_id=11111", "$G/v24.0/1234?phone_number_id=11111", "$G/v24.0/22222?phone_number_id=11111",
    "$G/v24.0/11111?phone_number_id=11111", "$G/v24.0/99887766/x?phone_number_id=11111"] as $url) {
    $denied('GET', $url);
}
$denied('DELETE', $meta);
foreach (['http://lookaside.fbsbx.com/a', 'https://lookaside.fbsbx.com:8443/a', 'https://u@lookaside.fbsbx.com/a',
    'https://lookaside.fbsbx.com./a', 'https:/lookaside.fbsbx.com/a', "$M/a#f"] as $url) {
    $denied('GET', $url, $bearer);
}
$denied('POST', $file, $bearer, 'post');
$denied('GET', $file, [], 'no token');
$denied('GET', $file, $bearer + ['Cookie' => 'a=b'], 'cookie');
ck(CatalogProxy::request(false, ['method' => 'GET'], 'https://scontent.fbsbx.com/a') === false, 'other fbsbx hosts are not opened by this adapter');
// Stopping at the size limit is told apart from a network failure, only for a media file.
$code = static function (string $url, array $h) use ($run): string { $r = $run('GET', $url, $h, ''); return $r instanceof WP_Error ? $r->code : 'response'; };
$GLOBALS['offer'] = 16 * 1024 * 1024 + 1;
ck($code($file, $bearer) === 'commerce_proxy_media_too_large', 'media over the cap');
$GLOBALS['offer'] = 600000;
ck($code($meta, $headers) === 'commerce_proxy_transport', 'other overflows keep their error');
$GLOBALS['offer'] = 10; $GLOBALS['broken'] = true;
ck($code($file, $bearer) === 'commerce_proxy_transport', 'a broken media transfer is a transport failure');
unset($GLOBALS['offer'], $GLOBALS['broken']);
$GLOBALS['settings'] = [];
$denied('GET', $file, $bearer, 'WhatsApp not configured');
// Outgoing media: one upload route of the configured number, with its own body limit and timeout.
$upload = "$G/v24.0/11111/media";
$multipart = ['Authorization' => 'Bearer synthetic', 'Content-Type' => 'multipart/form-data; boundary=bakata-0123abcd'];
$denied('POST', $upload, $multipart, 'upload without ids');
$GLOBALS['settings'] = ['phone_number_id' => '11111', 'waba_id' => '22222'];
$bytes = "--bakata-0123abcd\r\n\x00\xff\x89PNG\r\n\x1a\n" . implode('', array_map('chr', range(0, 255))) . "\r\n--bakata-0123abcd--\r\n";
$result = $run('POST', $upload, $multipart, $bytes);
ck(is_array($result) && $result['response']['code'] === 200 && $GLOBALS['inits'] === 1 && $GLOBALS['last'] === $upload, 'upload route');
$o = $GLOBALS['opts'];
ck($o[CURLOPT_POSTFIELDS] === $bytes, 'multipart bytes preserved');
ck($o[CURLOPT_HTTPHEADER] === ['Authorization: Bearer synthetic', 'Content-Type: multipart/form-data; boundary=bakata-0123abcd'], 'upload headers');
ck($o[CURLOPT_TIMEOUT] === 60 && $o[CURLOPT_PROXY] === 'https://bakata-commerce-proxy:8443' && $o[CURLOPT_FOLLOWLOCATION] === false
    && $o[CURLOPT_SSL_VERIFYPEER] === true, 'upload transport options');
ck($o[CURLOPT_WRITEFUNCTION](null, str_repeat('a', 600000)) === 0, 'upload answer keeps the 512 KiB cap');
$run('POST', $send, $headers, '{}');
ck($GLOBALS['opts'][CURLOPT_TIMEOUT] === 20, 'messages keep the ordinary timeout');
// 16 MiB file plus 64 KiB of multipart overhead, only on the upload route.
$max = 16 * 1024 * 1024 + 65536;
ck(is_array($run('POST', $upload, $multipart, str_repeat('a', $max))) && $GLOBALS['inits'] === 1, 'upload at the body limit');
$over = $run('POST', $upload, $multipart, str_repeat('a', $max + 1));
ck($over instanceof WP_Error && $over->code === 'commerce_proxy_denied' && $GLOBALS['inits'] === 0, 'upload over the body limit');
ck(is_array($run('POST', $send, $headers, str_repeat('a', 65536))) && $GLOBALS['inits'] === 1, 'messages at 65536 bytes');
$over = $run('POST', $send, $headers, str_repeat('a', 65537));
ck($over instanceof WP_Error && $over->code === 'commerce_proxy_denied' && $GLOBALS['inits'] === 0, 'messages over 65536 bytes');
foreach ([['POST', "$G/v24.0/99999/media"], ['POST', "$G/v24.0/22222/media"], ['POST', "$G/v23.0/11111/media"],
    ['POST', "$upload?x=1"], ['POST', "$upload/"], ['POST', "$upload/123456"], ['GET', $upload], ['PUT', $upload], ['DELETE', $upload],
    ['POST', "$G/v24.0/99887766"], ['POST', "$G/v24.0/22222/message_templates"]] as [$method, $url]) {
    $denied($method, $url, $multipart);
}
echo json_encode(['status' => 'PASS']) . "\n";
}

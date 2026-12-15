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
function curl_errno(object $h): int {
    return (int) ($GLOBALS['errno'] ?? 0);
}
function error_log(string $message): bool {
    $GLOBALS['logs'][] = $message;
    return true;
}
function curl_exec(object $h): bool {
    ++$GLOBALS['execs'];
    $options = $GLOBALS['options'];
    if ($GLOBALS['mode'] === 'feed_total') {
        // Feed a total in 64 KiB chunks (the last one may be partial),
        // generated inside the loop, stopping at the first short write
        // exactly like libcurl aborting on a 0 return.
        $write = $options[CURLOPT_WRITEFUNCTION];
        $total = (int) ($GLOBALS['feed_total'] ?? 0);
        $chunkSize = (int) ($GLOBALS['feed_chunk_size'] ?? 65536);
        $GLOBALS['cap_calls'] = 0;
        $GLOBALS['cap_offered'] = 0;
        $GLOBALS['cap_accepted'] = 0;
        $GLOBALS['cap_network'] = null;
        $done = 0;
        while ($done < $total) {
            $len = min($chunkSize, $total - $done);
            ++$GLOBALS['cap_calls'];
            $GLOBALS['cap_offered'] += $len;
            $written = $write($h, str_repeat('x', $len));
            if ($written !== $len) {
                $GLOBALS['overflow'] = 0;
                $GLOBALS['errno'] = 23;
                $GLOBALS['size_download'] = $GLOBALS['cap_accepted'];
                return false;
            }
            $GLOBALS['cap_accepted'] += $len;
            $done += $len;
        }
        $GLOBALS['size_download'] = $GLOBALS['cap_accepted'];
        return true;
    }
    if ($GLOBALS['mode'] === 'feed_gzip') {
        // Simulate libcurl: only a captured CURLOPT_ENCODING of '' or
        // 'gzip' transparently decompresses. Without it the compressed
        // bytes would reach the callback and the case must fail.
        $write = $options[CURLOPT_WRITEFUNCTION];
        $fixture = (string) ($GLOBALS['gzip_fixture'] ?? '');
        $GLOBALS['cap_calls'] = 0;
        $GLOBALS['cap_offered'] = 0;
        $GLOBALS['cap_accepted'] = 0;
        $GLOBALS['cap_network'] = 0;
        $encoding = $options[CURLOPT_ENCODING] ?? null;
        if ($encoding !== '' && $encoding !== 'gzip') {
            $raw = (string) file_get_contents($fixture);
            $GLOBALS['cap_network'] = strlen($raw);
            $GLOBALS['cap_offered'] = strlen($raw);
            $written = $write($h, $raw);
            if ($written !== strlen($raw)) {
                $GLOBALS['overflow'] = 0;
                $GLOBALS['errno'] = 23;
                $GLOBALS['size_download'] = $GLOBALS['cap_network'];
                return false;
            }
            $GLOBALS['cap_accepted'] = strlen($raw);
            $GLOBALS['size_download'] = $GLOBALS['cap_network'];
            return true;
        }
        $fh = fopen($fixture, 'rb');
        if ($fh === false) {
            return false;
        }
        $ctx = inflate_init(ZLIB_ENCODING_GZIP);
        if ($ctx === false) {
            fclose($fh);
            return false;
        }
        while (($raw = fread($fh, 256)) !== false && $raw !== '') {
            $GLOBALS['cap_network'] += strlen($raw);
            $inflated = inflate_add($ctx, $raw);
            if ($inflated === false) {
                fclose($fh);
                return false;
            }
            foreach (str_split($inflated, 65536) as $slice) {
                ++$GLOBALS['cap_calls'];
                $GLOBALS['cap_offered'] += strlen($slice);
                $written = $write($h, $slice);
                if ($written !== strlen($slice)) {
                    $GLOBALS['overflow'] = 0;
                    $GLOBALS['errno'] = 23;
                    $GLOBALS['size_download'] = $GLOBALS['cap_network'];
                    fclose($fh);
                    return false;
                }
                $GLOBALS['cap_accepted'] += strlen($slice);
            }
        }
        fclose($fh);
        $GLOBALS['size_download'] = $GLOBALS['cap_network'];
        return true;
    }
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
function curl_getinfo(object $h, ?int $option = null): mixed {
    if ($option === null) {
        return [
            'http_code' => $GLOBALS['status'] ?? 200,
            'size_download' => $GLOBALS['size_download'] ?? ($GLOBALS['downloaded'] ?? 0),
            'time_total' => (float) ($GLOBALS['time_total'] ?? 0.25),
        ];
    }
    if ($option === CURLINFO_RESPONSE_CODE) {
        return $GLOBALS['status'] ?? 200;
    }
    if ($option === CURLINFO_SIZE_DOWNLOAD) {
        return $GLOBALS['size_download'] ?? ($GLOBALS['downloaded'] ?? 0);
    }
    if ($option === CURLINFO_TOTAL_TIME) {
        return (float) ($GLOBALS['time_total'] ?? 0.25);
    }
    return $GLOBALS['status'] ?? 200;
}
function curl_close(object $h): void { ++$GLOBALS['closes']; }
}

namespace {
require dirname(__DIR__, 2) . '/wp-content/plugins/bakata-core/src/Commerce/CatalogProxy.php';
use Bakata\Core\Commerce\CatalogProxy;
foreach (explode(' ', 'CURLPROXY_HTTPS CURLAUTH_BASIC CURLPROTO_HTTPS CURLINFO_RESPONSE_CODE CURLOPT_PROXY CURLOPT_PROXYTYPE CURLOPT_PROXYAUTH CURLOPT_PROXYUSERPWD CURLOPT_NOPROXY CURLOPT_PROXY_SSL_VERIFYPEER CURLOPT_PROXY_SSL_VERIFYHOST CURLOPT_PROXY_CAINFO CURLOPT_SSL_VERIFYPEER CURLOPT_SSL_VERIFYHOST CURLOPT_CAINFO CURLOPT_PROTOCOLS CURLOPT_REDIR_PROTOCOLS CURLOPT_FOLLOWLOCATION CURLOPT_MAXREDIRS CURLOPT_CONNECTTIMEOUT CURLOPT_TIMEOUT CURLOPT_CUSTOMREQUEST CURLOPT_HTTPHEADER CURLOPT_SUPPRESS_CONNECT_HEADERS CURLOPT_WRITEFUNCTION CURLOPT_HEADERFUNCTION CURLOPT_POSTFIELDS CURLOPT_USERAGENT CURLOPT_HTTP_VERSION CURL_HTTP_VERSION_1_1 CURLOPT_ENCODING CURLOPT_SSLVERSION CURLOPT_PROXY_SSLVERSION CURL_SSLVERSION_TLSv1_2 CURLINFO_SIZE_DOWNLOAD CURLINFO_TOTAL_TIME') as $i => $name) {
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
    $GLOBALS['logs'] = [];
    $GLOBALS['errno'] = 0;
    $GLOBALS['size_download'] = null;
    $GLOBALS['time_total'] = null;
    $GLOBALS['chunk'] = null;
    $GLOBALS['chunk_count'] = 0;
    $GLOBALS['stream_calls'] = 0;
    $GLOBALS['downloaded'] = 0;
    $GLOBALS['feed_total'] = 0;
    $GLOBALS['feed_chunk_size'] = 65536;
    $GLOBALS['gzip_fixture'] = null;
    $GLOBALS['cap_calls'] = 0;
    $GLOBALS['cap_offered'] = 0;
    $GLOBALS['cap_accepted'] = 0;
    $GLOBALS['cap_network'] = null;
}
function parse_memory_limit_bytes(string $value): int {
    $value = trim($value);
    if ($value === '-1' || $value === '') {
        return -1;
    }
    $unit = strtolower(substr($value, -1));
    $number = (int) $value;
    return match ($unit) {
        'g' => $number * 1073741824,
        'm' => $number * 1048576,
        'k' => $number * 1024,
        default => $number,
    };
}
function make_gzip_fixture(): string {
    ck(function_exists('deflate_init') && function_exists('inflate_init'), 'zlib unavailable for gzip cap case');
    $path = tempnam(sys_get_temp_dir(), 'bakata-cap-gzip-');
    ck($path !== false, 'cannot create gzip fixture');
    $fh = fopen($path, 'wb');
    ck($fh !== false, 'cannot write gzip fixture');
    try {
        $ctx = deflate_init(ZLIB_ENCODING_GZIP);
        ck($ctx !== false, 'deflate_init failed');
        $zeros = str_repeat("\0", 1048576);
        for ($i = 0; $i < 40; ++$i) {
            $chunk = deflate_add($ctx, $zeros);
            ck($chunk !== false, 'deflate_add failed');
            fwrite($fh, $chunk);
        }
        $tail = deflate_add($ctx, '', ZLIB_FINISH);
        ck($tail !== false, 'deflate finish failed');
        fwrite($fh, $tail);
    } finally {
        fclose($fh);
    }
    return $path;
}
/** Ordered cap-case specifications; one child process runs each case. */
function cap_case_specs(): array {
    return [
        'categories_under_512k' => ['kind' => 'total', 'args' => ['method' => 'GET'], 'url' => 'https://api.dropi.co/integrations/categories/', 'total' => 262144, 'expected' => 'array', 'limit' => 524288, 'calls' => 4, 'accepted' => 262144, 'offered' => 262144, 'returned' => 262144, 'profile' => 'small'],
        'categories_exact_512k' => ['kind' => 'total', 'args' => ['method' => 'GET'], 'url' => 'https://api.dropi.co/integrations/categories/', 'total' => 524288, 'expected' => 'array', 'limit' => 524288, 'calls' => 8, 'accepted' => 524288, 'offered' => 524288, 'returned' => 524288, 'profile' => 'small'],
        'categories_512k_plus1' => ['kind' => 'total', 'args' => ['method' => 'GET'], 'url' => 'https://api.dropi.co/integrations/categories/', 'total' => 524289, 'expected' => 'transport', 'limit' => 524288, 'calls' => 9, 'accepted' => 524288, 'offered' => 524289, 'returned' => 0, 'profile' => 'small'],
        'categories_over_512k' => ['kind' => 'total', 'args' => ['method' => 'GET'], 'url' => 'https://api.dropi.co/integrations/categories/', 'total' => 1048576, 'expected' => 'transport', 'limit' => 524288, 'calls' => 9, 'accepted' => 524288, 'offered' => 589824, 'returned' => 0, 'profile' => 'small'],
        'categories_limit_arg_injected' => ['kind' => 'total', 'args' => ['method' => 'GET', 'limit_response_size' => 33554432], 'url' => 'https://api.dropi.co/integrations/categories/', 'total' => 1048576, 'expected' => 'transport', 'limit' => 524288, 'calls' => 9, 'accepted' => 524288, 'offered' => 589824, 'returned' => 0, 'profile' => 'small'],
        'products_v2_over_512k' => ['kind' => 'total', 'args' => ['method' => 'GET'], 'url' => 'https://api.dropi.co/integrations/products/v2/99', 'total' => 1048576, 'expected' => 'transport', 'limit' => 524288, 'calls' => 9, 'accepted' => 524288, 'offered' => 589824, 'returned' => 0, 'profile' => 'small'],
        'products_index_18mib' => ['kind' => 'total', 'args' => ['method' => 'POST', 'body' => '{}'], 'url' => 'https://api.dropi.co/integrations/products/index', 'total' => 18874368, 'expected' => 'array', 'limit' => 33554432, 'calls' => 288, 'accepted' => 18874368, 'offered' => 18874368, 'returned' => 18874368, 'profile' => 'medium'],
        'products_index_exact_32mib' => ['kind' => 'total', 'args' => ['method' => 'POST', 'body' => '{}'], 'url' => 'https://api.dropi.co/integrations/products/index', 'total' => 33554432, 'expected' => 'array', 'limit' => 33554432, 'calls' => 512, 'accepted' => 33554432, 'offered' => 33554432, 'returned' => 33554432, 'profile' => 'large'],
        'products_index_over_32mib' => ['kind' => 'total', 'args' => ['method' => 'POST', 'body' => '{}'], 'url' => 'https://api.dropi.co/integrations/products/index', 'total' => 33554433, 'expected' => 'transport', 'limit' => 33554432, 'calls' => 513, 'accepted' => 33554432, 'offered' => 33554433, 'returned' => 0, 'profile' => 'large'],
        'products_index_gzip_40mib' => ['kind' => 'gzip', 'args' => ['method' => 'POST', 'body' => '{}'], 'url' => 'https://api.dropi.co/integrations/products/index', 'expected' => 'transport', 'limit' => 33554432, 'returned' => 0, 'profile' => 'gzip'],
        'denied_get_products_index' => ['kind' => 'denied', 'args' => ['method' => 'GET'], 'url' => 'https://api.dropi.co/integrations/products/index', 'expected' => 'denied', 'returned' => 0, 'profile' => 'none'],
        'denied_post_index_query' => ['kind' => 'denied', 'args' => ['method' => 'POST', 'body' => '{}'], 'url' => 'https://api.dropi.co/integrations/products/index?x=1', 'expected' => 'denied', 'returned' => 0, 'profile' => 'none'],
        'header_overflow_products_index' => ['kind' => 'header_overflow', 'args' => ['method' => 'POST', 'body' => '{}'], 'url' => 'https://api.dropi.co/integrations/products/index', 'expected' => 'transport', 'returned' => 0, 'profile' => 'none'],
    ];
}
function run_cap_case(string $id, ?string $gzipFixture): array {
    $specs = cap_case_specs();
    ck(isset($specs[$id]), 'unknown cap case ' . $id);
    $spec = $specs[$id];
    $generatedFixture = null;
    $fixtureBytes = null;
    if ($spec['kind'] === 'gzip') {
        $generatedFixture = $gzipFixture === null ? make_gzip_fixture() : null;
        $fixture = $gzipFixture ?? $generatedFixture;
        $fixtureBytes = filesize($fixture);
        ck($fixtureBytes !== false && $fixtureBytes > 0, 'gzip fixture size');
        reset_run('feed_gzip');
        $GLOBALS['gzip_fixture'] = $fixture;
    } elseif ($spec['kind'] === 'header_overflow') {
        reset_run('header-overflow');
    } else {
        reset_run('feed_total');
        $GLOBALS['feed_total'] = $spec['total'] ?? 0;
        $GLOBALS['feed_chunk_size'] = 65536;
    }
    $memoryLimitIni = (string) ini_get('memory_limit');
    $memoryLimitBytes = parse_memory_limit_bytes($memoryLimitIni);
    ck($memoryLimitBytes === -1 || $memoryLimitBytes >= 134217728, 'STOP effective memory_limit below 128MiB: ' . $memoryLimitIni);
    $usageBeforeFalse = memory_get_usage(false);
    $usageBeforeTrue = memory_get_usage(true);
    if (function_exists('memory_reset_peak_usage')) {
        memory_reset_peak_usage();
    }
    $peakBeforeFalse = memory_get_peak_usage(false);
    $peakBeforeTrue = memory_get_peak_usage(true);
    $GLOBALS['can'] = true;
    try {
        $result = CatalogProxy::request(false, $spec['args'], $spec['url']);
        $peakAfterFalse = memory_get_peak_usage(false);
        $peakAfterTrue = memory_get_peak_usage(true);
        $usageAfterFalse = memory_get_usage(false);
        $usageAfterTrue = memory_get_usage(true);
        $returnedBytes = is_array($result) ? strlen($result['body']) : 0;
        $resultType = is_array($result) ? 'array' : $result->code;
        $log = $GLOBALS['logs'][count($GLOBALS['logs']) - 1] ?? '';
        if ($spec['expected'] === 'array') {
            ck(is_array($result) && $result['response']['code'] === 200, $id . ': expected 200 array');
        } elseif ($spec['expected'] === 'transport') {
            ck($result instanceof WP_Error && $result->code === 'commerce_proxy_transport', $id . ': expected transport error');
        } else {
            ck($result instanceof WP_Error && $result->code === 'commerce_proxy_denied', $id . ': expected denied');
        }
        ck($returnedBytes === $spec['returned'], $id . ': returned body bytes');
        $calls = (int) ($GLOBALS['cap_calls'] ?? 0);
        $offered = (int) ($GLOBALS['cap_offered'] ?? 0);
        $accepted = (int) ($GLOBALS['cap_accepted'] ?? 0);
        $network = $GLOBALS['cap_network'] === null ? null : (int) $GLOBALS['cap_network'];
        $options = $GLOBALS['options'] ?? [];
        if ($spec['kind'] === 'denied') {
            ck($calls === 0 && $offered === 0 && $accepted === 0, $id . ': denied fed bytes');
            ck($GLOBALS['inits'] === 0 && $GLOBALS['execs'] === 0, $id . ': denied touched transport');
            ck($GLOBALS['logs'] === [], $id . ': denied logged');
        } elseif ($spec['kind'] === 'header_overflow') {
            ck($GLOBALS['overflow'] === 0, $id . ': header callback did not stop');
            ck($GLOBALS['inits'] === 1 && $GLOBALS['execs'] === 1 && $GLOBALS['closes'] === 1, $id . ': header transport counts');
            ck($GLOBALS['logs'] === [], $id . ': header overflow logged as body overflow');
        } else {
            ck($GLOBALS['closes'] === 1, $id . ': handle not closed once');
            // M11: pinned transport options must survive every cap case.
            ck(($options[CURLOPT_CONNECTTIMEOUT] ?? null) === 5, $id . ': connect timeout');
            ck(($options[CURLOPT_TIMEOUT] ?? null) === 20, $id . ': total timeout');
            ck(($options[CURLOPT_ENCODING] ?? null) === '', $id . ': encoding option');
            ck(($options[CURLOPT_FOLLOWLOCATION] ?? null) === false, $id . ': follow location');
            ck(($options[CURLOPT_MAXREDIRS] ?? null) === 0, $id . ': max redirs');
            ck(($options[CURLOPT_SSL_VERIFYPEER] ?? null) === true && ($options[CURLOPT_SSL_VERIFYHOST] ?? null) === 2, $id . ': origin TLS');
            ck(($options[CURLOPT_PROXY_SSL_VERIFYPEER] ?? null) === true && ($options[CURLOPT_PROXY_SSL_VERIFYHOST] ?? null) === 2, $id . ': proxy TLS');
            ck(($options[CURLOPT_SSLVERSION] ?? null) === CURL_SSLVERSION_TLSv1_2, $id . ': origin TLS version');
            ck(($options[CURLOPT_PROXY_SSLVERSION] ?? null) === CURL_SSLVERSION_TLSv1_2, $id . ': proxy TLS version');
            $path = (string) parse_url($spec['url'], PHP_URL_PATH);
            $overflow = $spec['expected'] === 'transport' ? 1 : 0;
            $expectedErrno = $overflow === 1 ? 23 : 0;
            $expectedSize = $spec['kind'] === 'gzip' ? $network : $accepted;
            ck(str_contains($log, 'path=' . $path . ' '), $id . ': log path');
            ck(str_contains($log, 'http_code=200'), $id . ': log http_code');
            ck(str_contains($log, 'errno=' . $expectedErrno . ' '), $id . ': log errno');
            ck(str_contains($log, 'body_bytes=' . $accepted . ' '), $id . ': log body_bytes');
            ck(str_contains($log, 'size_download=' . $expectedSize . '.'), $id . ': log size_download');
            ck(str_contains($log, 'time_total=0.250000'), $id . ': log time_total');
            ck(str_contains($log, 'overflow=' . $overflow . ' '), $id . ': log overflow');
            ck(str_contains($log, 'limit=' . $spec['limit']), $id . ': log limit');
            ck(!str_contains($log, str_repeat('x', 100)), $id . ': log leaked body');
            if ($spec['kind'] === 'gzip') {
                ck($network !== null && $network > 0 && $network < 1048576, $id . ': gzip network bytes');
                ck($network < $fixtureBytes, $id . ': gzip feeding did not stop on abort');
                ck($accepted <= 33554432 && 33554432 < $offered, $id . ': gzip accepted/offered bounds');
                ck($offered - $accepted <= 65536, $id . ': gzip crossing slice');
                ck($expectedSize !== $accepted, $id . ': size_download must differ from body_bytes');
            } else {
                ck($calls === $spec['calls'], $id . ': stream calls');
                ck($accepted === $spec['accepted'], $id . ': accepted bytes');
                ck($offered === $spec['offered'], $id . ': offered bytes');
            }
        }
        $deltaFalse = max(0, $peakAfterFalse - $peakBeforeFalse);
        $deltaTrue = max(0, $peakAfterTrue - $peakBeforeTrue);
        if ($spec['profile'] === 'small') {
            ck($deltaFalse <= $accepted + 1048576, $id . ': delta peak false');
            ck($deltaTrue <= 2097152, $id . ': delta peak true');
        } elseif ($spec['profile'] === 'medium') {
            ck($deltaFalse >= $accepted - 65536 && $deltaFalse <= $accepted + 4194304, $id . ': delta peak false');
            ck($deltaTrue <= 50331648, $id . ': delta peak true');
        } elseif ($spec['profile'] === 'large') {
            ck($deltaFalse >= 33554432 - 65536 && $deltaFalse <= 33554432 + 4194304, $id . ': delta peak false');
            ck($deltaTrue <= 83886080, $id . ': delta peak true');
        } elseif ($spec['profile'] === 'gzip') {
            ck($deltaFalse <= 33554432 + 4194304, $id . ': delta peak false');
            ck($deltaTrue <= 83886080, $id . ': delta peak true');
        }
        if ($memoryLimitBytes > 0) {
            ck($peakAfterFalse <= (int) (0.75 * $memoryLimitBytes), $id . ': peak false over 75% memory_limit');
            ck($peakAfterTrue <= (int) (0.90 * $memoryLimitBytes), $id . ': peak true over 90% memory_limit');
        }
        $report = [
            'case' => $id,
            'kind' => $spec['kind'],
            'result' => $resultType,
            'calls' => $calls,
            'offered' => $offered,
            'accepted' => $accepted,
            'network' => $network,
            'fixture_bytes' => $fixtureBytes,
            'returned_body_bytes' => $returnedBytes,
            'inits' => $GLOBALS['inits'],
            'execs' => $GLOBALS['execs'],
            'closes' => $GLOBALS['closes'],
            'log' => $log,
            'memory' => [
                'usage_before_false' => $usageBeforeFalse,
                'usage_before_true' => $usageBeforeTrue,
                'peak_before_false' => $peakBeforeFalse,
                'peak_before_true' => $peakBeforeTrue,
                'peak_after_false' => $peakAfterFalse,
                'peak_after_true' => $peakAfterTrue,
                'delta_peak_false' => $deltaFalse,
                'delta_peak_true' => $deltaTrue,
                'usage_after_false' => $usageAfterFalse,
                'usage_after_true' => $usageAfterTrue,
            ],
            'memory_limit_ini' => $memoryLimitIni,
            'memory_limit_bytes' => $memoryLimitBytes,
            'max_execution_time_ini' => (string) ini_get('max_execution_time'),
            'php_sapi' => PHP_SAPI,
        ];
        unset($result);
        $report['memory']['usage_after_unset_false'] = memory_get_usage(false);
        $report['memory']['usage_after_unset_true'] = memory_get_usage(true);
        return $report;
    } finally {
        if ($generatedFixture !== null) {
            unlink($generatedFixture);
        }
    }
}
$capCaseId = null;
$capCaseGzipFixture = null;
foreach (($argv ?? []) as $arg) {
    if (is_string($arg) && str_starts_with($arg, '--cap-case=')) {
        $capCaseId = substr($arg, strlen('--cap-case='));
    }
    if (is_string($arg) && str_starts_with($arg, '--gzip-fixture=')) {
        $capCaseGzipFixture = substr($arg, strlen('--gzip-fixture='));
    }
}
if ($capCaseId !== null) {
    // Child process for one cap case: fresh constants and memory peaks.
    $childConfig = tempnam(sys_get_temp_dir(), 'c1-cap-');
    $childCa = tempnam(sys_get_temp_dir(), 'c1-cap-ca-');
    ck($childConfig !== false && $childCa !== false, 'cannot create cap-case fixture');
    try {
        $pem = "-----BEGIN CERTIFICATE-----\n" . chunk_split(base64_encode('proxy-and-provider-ca'), 64, "\n") . "-----END CERTIFICATE-----\n";
        file_put_contents($childCa, $pem);
        file_put_contents($childConfig, json_encode([
            'proxy' => 'https://bakata-commerce-proxy:8443',
            'credential' => 'wordpress:synthetic-only',
            'proxy_ca' => $childCa,
            'provider_ca' => $childCa,
        ], JSON_THROW_ON_ERROR));
        define('BAKATA_COMMERCE_PROXY_CONFIG', $childConfig);
        echo json_encode(run_cap_case($capCaseId, $capCaseGzipFixture)) . "\n";
    } finally {
        unlink($childConfig);
        unlink($childCa);
    }
    return;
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

    // Per-endpoint response caps: one fresh child process per case so
    // memory peaks are isolated. Children feed 64 KiB chunks (or the
    // gzip fixture) through the captured write callback and stop at
    // the first short write, mirroring libcurl aborting the transfer.
    $capReport = [];
    $gzipFixture = make_gzip_fixture();
    try {
        foreach (array_keys(cap_case_specs()) as $capCaseId) {
            $command = [PHP_BINARY, '-n', __FILE__, '--cap-case=' . $capCaseId];
            if ($capCaseId === 'products_index_gzip_40mib') {
                $command[] = '--gzip-fixture=' . $gzipFixture;
            }
            $pipes = [];
            $process = proc_open($command, [0 => ['pipe', 'r'], 1 => ['pipe', 'w'], 2 => ['pipe', 'w']], $pipes);
            ck($process !== false, 'cap case process ' . $capCaseId);
            fclose($pipes[0]);
            $childOut = stream_get_contents($pipes[1]);
            fclose($pipes[1]);
            $childErr = stream_get_contents($pipes[2]);
            fclose($pipes[2]);
            $childCode = proc_close($process);
            ck($childCode === 0, 'cap case ' . $capCaseId . ' failed: ' . trim((string) $childErr) . ' ' . trim((string) $childOut));
            $decoded = json_decode(trim((string) $childOut), true);
            ck(is_array($decoded) && ($decoded['case'] ?? null) === $capCaseId, 'cap case report ' . $capCaseId);
            $capReport[] = $decoded;
        }
    } finally {
        unlink($gzipFixture);
    }
    ck(count($capReport) === count(cap_case_specs()), 'cap case count');

    // M7: endpoint discrimination is exact (method + host + path), never
    // substring based. Via request() lookalikes are denied before
    // transport, so the private discriminator is exercised directly.
    $limitMethod = new ReflectionMethod(CatalogProxy::class, 'responseBodyLimit');
    $limitMethod->setAccessible(true);
    foreach ([
        ['POST', 'https://api.dropi.co/integrations/products/index', 33554432],
        ['post', 'https://api.dropi.co/integrations/products/index', 33554432],
        ['GET', 'https://api.dropi.co/integrations/products/index', 524288],
        ['POST', 'https://api.dropi.co/integrations/products/index/', 524288],
        ['POST', 'https://api.dropi.co/integrations/products/index-evil', 524288],
        ['POST', 'https://api.dropi.co:8443/integrations/products/index', 524288],
        ['POST', 'https://API.DROPI.CO/integrations/products/index', 524288],
        ['GET', 'https://api.dropi.co/integrations/categories/', 524288],
        ['GET', 'https://api.dropi.co/integrations/products/v2/99', 524288],
    ] as [$discMethod, $discUrl, $discExpected]) {
        ck($limitMethod->invoke(null, $discUrl, $discMethod) === $discExpected,
            'responseBodyLimit discrimination ' . $discMethod . ' ' . $discUrl);
    }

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

    echo json_encode(['status' => 'PASS', 'fault_cases' => $cases, 'network' => false, 'response_cap_cases' => $capReport]) . "\n";
} finally {
    unlink($config);
    unlink($ca);
    unlink($spare);
}
}

<?php
declare(strict_types=1);
// Standalone: WordPress is stubbed, the vendor ProductsModel is a fake
// whose getCategories() mode is switchable; no network. The remote stub
// fails by default (switchable for the union case below), so probe
// outcomes stay observable through the union semantics: the remote read
// is now attempted on every cache miss, even after a probe success.
// Run: php wp-content/plugins/bakata-core/tests/test_dropify_category_vendor_probe.php

class WP_Error {}

$GLOBALS['transients'] = [];
$GLOBALS['transient_sets'] = [];
$GLOBALS['remote_calls'] = 0;
$GLOBALS['remote_error'] = true;
$GLOBALS['remote_body'] = '';

function get_transient($key) { return $GLOBALS['transients'][$key] ?? false; }
function set_transient($key, $value, $ttl = 0) {
    $GLOBALS['transients'][$key] = $value;
    $GLOBALS['transient_sets'][] = [$key, $value, $ttl];
    return true;
}
function wp_remote_get($url, $args = []) {
    ++$GLOBALS['remote_calls'];
    if ($GLOBALS['remote_error']) {
        return new WP_Error();
    }
    return ['response' => ['code' => 200], 'body' => $GLOBALS['remote_body']];
}
function wp_remote_retrieve_response_code($response) { return $response['response']['code'] ?? 0; }
function wp_remote_retrieve_body($response) { return $response['body'] ?? ''; }
function is_wp_error($value) { return $value instanceof WP_Error; }

// Attested vendor accessor shape, so the remote fallback is reached
// (and stubbed to fail) whenever the probe yields nothing usable.
class JPIODFW_TokenModel
{
    public function getTokenById($id)
    {
        return (int) $id === 2
            ? [(object) ['id' => 2, 'store' => 'Fixture', 'token' => 'fixture-token-canary']]
            : [];
    }
}

class JPIODFW_ProductsModel
{
    public static string $mode = 'ok';
    public static bool $echoInstance = false;
    public static bool $throwInstance = false;
    private static ?self $instance = null;

    public static function GetInstance(): self
    {
        if (self::$echoInstance) {
            echo 'INSTANCE-NOISE-THAT-MUST-NOT-LEAK';
        }
        if (self::$throwInstance) {
            throw new RuntimeException('instance failure');
        }
        return self::$instance ??= new self();
    }

    public function getCategories()
    {
        // Vendor noise must never reach the admin page: the subscriber
        // discards anything echoed inside the probe.
        echo 'PROBE-NOISE-THAT-MUST-NOT-LEAK';
        return match (self::$mode) {
            'ok' => ['objects' => [(object) ['id' => 1248, 'name' => 'Ropa Deportiva']]],
            'union-probe' => ['objects' => [['id' => 1, 'name' => 'Hogar']]],
            'entry-keys-probe' => [['term_id' => 9, 'title' => 'ProbeCanaryName', 'slug' => 'probe-canary']],
            'throw' => throw new RuntimeException('vendor failure'),
            // Simulates a vendor signature requiring arguments: the
            // no-arg probe call raises ArgumentCountError.
            'needs-arg' => throw new ArgumentCountError(
                'JPIODFW_ProductsModel::getCategories() expects at least 1 argument, 0 given'
            ),
            default => 'Consulta no disponible.',
        };
    }
}

require dirname(__DIR__) . '/src/Commerce/CategoryNameMapper.php';
require dirname(__DIR__) . '/src/Commerce/DropifyCategoryNameFilter.php';

use Bakata\Core\Commerce\DropifyCategoryNameFilter as F;

$cases = 0;
function ck($yes, $msg) {
    global $cases;
    ++$cases;
    if (!$yes) {
        throw new RuntimeException($msg);
    }
}

// Probe success: maps, caches, leaks no echoed output. Changed
// expectation: union semantics attempt the remote read once even after
// a probe success (it fails here, so the probe map is used and cached).
JPIODFW_ProductsModel::$mode = 'ok';
ob_start();
$out = F::filter(['category' => ['1248'], 'pageSize' => 10]);
$leaked = ob_get_clean();
ck($out === ['category' => ['Ropa Deportiva'], 'pageSize' => 10], 'vendor probe maps numeric id');
ck($leaked === '', 'vendor probe output discarded');
ck($GLOBALS['remote_calls'] === 1, 'remote attempted once after probe success (union)');
ck(($GLOBALS['transients'][F::TRANSIENT] ?? null) === ['1248' => 'Ropa Deportiva'], 'probe map cached');
$diag = $GLOBALS['transients'][F::DIAG_TRANSIENT] ?? null;
ck(is_array($diag)
    && ($diag['probe_outcome'] ?? null) === 'map'
    && ($diag['remote_outcome'] ?? null) === 'http_error'
    && in_array('objects', $diag['top_keys'] ?? [], true)
    && !str_contains(json_encode($diag), 'Ropa Deportiva')
    && !str_contains(json_encode($diag), 'fixture-token-canary'),
    'probe-success diag: outcomes and key names only, no names or tokens');

// Probe returns an error string: unparsable -> remote fallback (stubbed
// to fail) -> payload byte-unchanged.
$GLOBALS['transients'] = [];
JPIODFW_ProductsModel::$mode = 'error';
ob_start();
$out = F::filter(['category' => ['1248']]);
$leaked = ob_get_clean();
ck($out === ['category' => ['1248']] && $leaked === '', 'probe error string fail-visible, no leak');
ck($GLOBALS['remote_calls'] === 2, 'remote fallback attempted after probe error');
$diag = $GLOBALS['transients'][F::DIAG_TRANSIENT] ?? null;
ck(is_array($diag)
    && ($diag['probe_outcome'] ?? null) === 'error_string'
    && ($diag['remote_outcome'] ?? null) === 'http_error'
    && in_array('string', $diag['top_keys'] ?? [], true), 'probe error-string diag outcome and string type marker');

// Probe throws: caught -> remote fallback -> unchanged.
$GLOBALS['transients'] = [];
JPIODFW_ProductsModel::$mode = 'throw';
ck(F::filter(['category' => ['1248']]) === ['category' => ['1248']], 'probe exception fail-visible');
ck($GLOBALS['remote_calls'] === 3, 'remote fallback attempted after probe exception');
$diag = $GLOBALS['transients'][F::DIAG_TRANSIENT] ?? null;
ck(is_array($diag) && ($diag['probe_outcome'] ?? null) === 'throw', 'probe exception diag outcome throw');

// GetInstance output is discarded and the probe still proceeds.
$GLOBALS['transients'] = [];
JPIODFW_ProductsModel::$mode = 'ok';
JPIODFW_ProductsModel::$echoInstance = true;
$callsBefore = $GLOBALS['remote_calls'];
ob_start();
$out = F::filter(['category' => ['1248'], 'pageSize' => 10]);
$leaked = ob_get_clean();
ck($out === ['category' => ['Ropa Deportiva'], 'pageSize' => 10] && $leaked === '', 'GetInstance echo discarded, probe proceeds');
// Changed expectation: remote is attempted once for the union even
// though the echoing probe succeeded.
ck($GLOBALS['remote_calls'] === $callsBefore + 1, 'remote attempted once after echoing GetInstance probe success');
JPIODFW_ProductsModel::$echoInstance = false;

// GetInstance throwing (after echoing) discards output, yields no
// mapping, and falls through to the remote read.
$GLOBALS['transients'] = [];
JPIODFW_ProductsModel::$echoInstance = true;
JPIODFW_ProductsModel::$throwInstance = true;
$callsBefore = $GLOBALS['remote_calls'];
ob_start();
$out = F::filter(['category' => ['1248']]);
$leaked = ob_get_clean();
ck($out === ['category' => ['1248']] && $leaked === '', 'GetInstance throw fail-visible, no leak');
ck($GLOBALS['remote_calls'] === $callsBefore + 1, 'remote fallback attempted after GetInstance throw');
JPIODFW_ProductsModel::$echoInstance = false;
JPIODFW_ProductsModel::$throwInstance = false;

// getCategories requiring arguments (ArgumentCountError on the no-arg
// probe call) falls through to the remote read without a fatal.
$GLOBALS['transients'] = [];
JPIODFW_ProductsModel::$mode = 'needs-arg';
$callsBefore = $GLOBALS['remote_calls'];
ob_start();
$out = F::filter(['category' => ['1248']]);
$leaked = ob_get_clean();
ck($out === ['category' => ['1248']] && $leaked === '', 'ArgumentCountError probe fail-visible, no leak');
ck($GLOBALS['remote_calls'] === $callsBefore + 1, 'remote fallback attempted after ArgumentCountError');
$diag = $GLOBALS['transients'][F::DIAG_TRANSIENT] ?? null;
ck(is_array($diag) && ($diag['probe_outcome'] ?? null) === 'throw', 'ArgumentCountError diag outcome throw');
JPIODFW_ProductsModel::$mode = 'ok';

// Union through the probe stub: probe {1: Hogar} + remote
// {2: Mascotas, 1: Cocina} => cached {1: Cocina, 2: Mascotas}, with the
// remote read attempted despite the probe success.
$GLOBALS['transients'] = [];
JPIODFW_ProductsModel::$mode = 'union-probe';
$GLOBALS['remote_error'] = false;
$GLOBALS['remote_body'] = json_encode([
    'isSuccess' => true,
    'objects' => [
        ['id' => 2, 'name' => 'Mascotas'],
        ['id' => 1, 'name' => 'Cocina'],
    ],
]);
$callsBefore = $GLOBALS['remote_calls'];
$out = F::filter(['category' => ['1', '2']]);
ck($out === ['category' => ['Cocina', 'Mascotas']], 'probe-file union remote wins conflict');
ck($GLOBALS['remote_calls'] === $callsBefore + 1, 'probe-file union remote attempted after probe success');
ck(($GLOBALS['transients'][F::TRANSIENT] ?? null) === ['1' => 'Cocina', '2' => 'Mascotas'], 'probe-file union map cached');
$diag = $GLOBALS['transients'][F::DIAG_TRANSIENT] ?? null;
ck(is_array($diag)
    && ($diag['probe_outcome'] ?? null) === 'map'
    && ($diag['remote_outcome'] ?? null) === 'map'
    && ($diag['entries_count'] ?? null) === 2, 'probe-file union diag outcomes and count');
$GLOBALS['remote_error'] = true;
$GLOBALS['remote_body'] = '';
JPIODFW_ProductsModel::$mode = 'ok';

// Probe entry_keys diag: parser-accepted term_id/title keys map, and
// diag carries exactly the first entry's key names (term_id/title/
// slug) — never the canary name or slug values. Remote stays failing,
// so the probe map is used and cached via the union.
$GLOBALS['transients'] = [];
JPIODFW_ProductsModel::$mode = 'entry-keys-probe';
$GLOBALS['remote_error'] = true;
$GLOBALS['remote_body'] = '';
$callsBefore = $GLOBALS['remote_calls'];
ob_start();
$out = F::filter(['category' => ['9']]);
$leaked = ob_get_clean();
ck($out === ['category' => ['ProbeCanaryName']] && $leaked === '', 'probe entry_keys stub maps via term_id/title, no leak');
ck($GLOBALS['remote_calls'] === $callsBefore + 1, 'probe entry_keys remote attempted in union');
ck(($GLOBALS['transients'][F::TRANSIENT] ?? null) === ['9' => 'ProbeCanaryName'], 'probe entry_keys map cached');
$diag = $GLOBALS['transients'][F::DIAG_TRANSIENT] ?? null;
ck(is_array($diag) && ($diag['entry_keys'] ?? null) === ['term_id', 'title', 'slug'], 'probe diag entry_keys contain term_id/title/slug key names');
$diagJson = json_encode($diag);
ck(!str_contains($diagJson, 'ProbeCanaryName') && !str_contains($diagJson, 'probe-canary'), 'probe diag contains no canary entry values');
JPIODFW_ProductsModel::$mode = 'ok';

echo json_encode(['status' => 'PASS', 'cases' => $cases]) . PHP_EOL;

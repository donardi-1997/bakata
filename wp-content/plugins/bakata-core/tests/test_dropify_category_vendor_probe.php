<?php
declare(strict_types=1);
// Standalone: WordPress is stubbed, the vendor ProductsModel is a fake
// whose getCategories() mode is switchable; no network. The remote stub
// always fails, so any mapping here must come from the vendor probe.
// Run: php wp-content/plugins/bakata-core/tests/test_dropify_category_vendor_probe.php

class WP_Error {}

$GLOBALS['transients'] = [];
$GLOBALS['transient_sets'] = [];
$GLOBALS['remote_calls'] = 0;

function get_transient($key) { return $GLOBALS['transients'][$key] ?? false; }
function set_transient($key, $value, $ttl = 0) {
    $GLOBALS['transients'][$key] = $value;
    $GLOBALS['transient_sets'][] = [$key, $value, $ttl];
    return true;
}
function wp_remote_get($url, $args = []) {
    ++$GLOBALS['remote_calls'];
    return new WP_Error();
}
function wp_remote_retrieve_response_code($response) { return 0; }
function wp_remote_retrieve_body($response) { return ''; }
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
    private static ?self $instance = null;

    public static function GetInstance(): self
    {
        return self::$instance ??= new self();
    }

    public function getCategories()
    {
        // Vendor noise must never reach the admin page: the subscriber
        // discards anything echoed inside the probe.
        echo 'PROBE-NOISE-THAT-MUST-NOT-LEAK';
        return match (self::$mode) {
            'ok' => ['objects' => [(object) ['id' => 1248, 'name' => 'Ropa Deportiva']]],
            'throw' => throw new RuntimeException('vendor failure'),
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

// Probe success: maps, caches, leaks no echoed output, never calls remote.
JPIODFW_ProductsModel::$mode = 'ok';
ob_start();
$out = F::filter(['category' => ['1248'], 'pageSize' => 10]);
$leaked = ob_get_clean();
ck($out === ['category' => ['Ropa Deportiva'], 'pageSize' => 10], 'vendor probe maps numeric id');
ck($leaked === '', 'vendor probe output discarded');
ck($GLOBALS['remote_calls'] === 0, 'remote read not needed after probe success');
ck(($GLOBALS['transients'][F::TRANSIENT] ?? null) === ['1248' => 'Ropa Deportiva'], 'probe map cached');

// Probe returns an error string: unparsable -> remote fallback (stubbed
// to fail) -> payload byte-unchanged.
$GLOBALS['transients'] = [];
JPIODFW_ProductsModel::$mode = 'error';
ob_start();
$out = F::filter(['category' => ['1248']]);
$leaked = ob_get_clean();
ck($out === ['category' => ['1248']] && $leaked === '', 'probe error string fail-visible, no leak');
ck($GLOBALS['remote_calls'] === 1, 'remote fallback attempted after probe error');

// Probe throws: caught -> remote fallback -> unchanged.
$GLOBALS['transients'] = [];
JPIODFW_ProductsModel::$mode = 'throw';
ck(F::filter(['category' => ['1248']]) === ['category' => ['1248']], 'probe exception fail-visible');
ck($GLOBALS['remote_calls'] === 2, 'remote fallback attempted after probe exception');

echo json_encode(['status' => 'PASS', 'cases' => $cases]) . PHP_EOL;

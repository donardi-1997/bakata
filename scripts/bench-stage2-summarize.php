<?php
declare(strict_types=1);

// Standalone benchmark for CommercialStage2Store::summarize().
//
// scope=PHP-only synthetic, NOT SQL/DB: there is no database here. The
// fake $wpdb below returns N in-memory rows shaped exactly like
// summarize()'s fallback SELECT (identity, opportunity, confidence,
// risk, pareto_layer, gates, profitability, record_payload), with a
// realistic ~1 KiB+ record_payload per row. The numbers measure the PHP
// memory/time cost of materializing and reducing the result set, not
// MySQL execution time. wall_ms therefore includes the fake driver
// building each row array and its JSON strings.
//
// The last synthetic row carries a schema-invalid gates column, which
// is exactly what makes production summarize() take the full-table PHP
// fallback; decoded_rows is the number of record_payload values that
// fallback then json_decode()s (1 here) even though every row and its
// payload is already resident in PHP memory.

if (!defined('ARRAY_A')) {
    define('ARRAY_A', 'ARRAY_A');
}

require __DIR__ . '/../wp-content/plugins/bakata-core/src/Intelligence/CommercialStage2Store.php';

use Bakata\Core\Intelligence\CommercialStage2Store as Store;

const BENCH_PAD = 128;

function ck(bool $ok, string $label = ''): void
{
    if (!$ok) {
        throw new RuntimeException('Benchmark assertion failed' . ($label !== '' ? ': ' . $label : ''));
    }
}

/**
 * One row in $wpdb result shape (every column a string or null, as
 * wpdb returns them). Deterministic (fixed fixture seed): every value
 * derives only from the index, so there is no randomness, no seed
 * state and no real product data.
 */
function benchRow(int $i, int $n): array
{
    $identity = hash('sha256', 'bench-stage2-' . $i);
    $layer = ($i % 5) + 1;
    $o = $i % 10 === 0 ? null : sprintf('%.2f', 100 - ($i % 100) * 0.5);
    $c = sprintf('%.2f', 50 + ($i % 50));
    $r = sprintf('%.2f', ($i * 7) % 100);
    $gates = [
        'G0' => true,
        'G1' => $i % 10 === 5 ? 'not_configured' : 'pass',
        'G2' => $i % 10 === 7 ? 'fail' : 'pass',
    ];
    $profitability = [
        'conservative' => ['status' => 'computed', 'E_CM_ship_cop' => -17476, 'CM_kept_cop' => -7175, 'CAC_max_cop' => 1200, 'missing_codes' => []],
        'base' => $i % 6 === 0
            ? ['status' => 'insufficient_cost_data', 'E_CM_ship_cop' => null, 'CM_kept_cop' => null, 'CAC_max_cop' => null, 'missing_codes' => ['acquisition_cost_unknown']]
            : ['status' => 'computed', 'E_CM_ship_cop' => -10933, 'CM_kept_cop' => -4175, 'CAC_max_cop' => 2500, 'missing_codes' => []],
        'favorable' => ['status' => 'computed', 'E_CM_ship_cop' => -6691, 'CM_kept_cop' => -2175, 'CAC_max_cop' => 3200, 'missing_codes' => []],
    ];
    $gatesColumn = (string) json_encode($gates, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    if ($i === $n - 1) {
        // The one schema-invalid row: corrupt JSON column, valid payload.
        $gates['G1'] = 'fail';
        $gatesColumn = 'not-json{';
    }
    $record = [
        'schema' => 'bakata-stage2-result-v1',
        'identity' => $identity,
        'prequal_evaluation_id' => hash('sha256', 'bench-prequal-eval'),
        'prequal_config_sha256' => hash('sha256', 'bench-prequal-config'),
        'prequal_rules_version' => 'prequal-1.1.0',
        'population_sha256' => hash('sha256', 'bench-population'),
        'stage2_config_sha256' => hash('sha256', 'bench-stage2-config'),
        'bos_version' => 'bos-1.0.0',
        'stage1_status' => 'apto',
        'indexes' => ['O' => $o, 'C' => $c, 'R' => $r],
        'pareto' => ['layer' => $layer, 'stratum' => 'hogar', 'track' => 'stock_known'],
        'gates' => $gates,
        'profitability' => $profitability,
        'category_key' => hash('sha256', 'hogar'),
        'provider_key' => (string) (1 + $i % 20),
        'store' => 'Tienda ' . (1 + $i % 5),
        'external_id' => (string) (100000 + $i),
        'evaluated_at' => 1796830000 + $i,
        'commercial_authorized' => false,
        'bos_manifest' => [
            'version' => 'bos-1.0.0',
            'population' => $n,
            'components' => [
                'O1' => ['included' => true, 'percentile' => 70, 'weight' => 1],
                'O2' => ['included' => true, 'percentile' => 40, 'weight' => 1],
                'O3' => ['included' => true, 'percentile' => 90, 'weight' => 1],
                'O4' => ['included' => false, 'reason' => 'non_informative'],
                'C1' => ['included' => true, 'percentile' => 60],
                'C2' => ['included' => true, 'percentile' => 100],
                'C3' => ['included' => true, 'percentile' => 100],
                'C4' => ['included' => true, 'percentile' => 100],
                'R2' => ['included' => true, 'percentile' => 30],
                'R3' => ['included' => true, 'percentile' => 45],
            ],
        ],
        'detail' => str_pad('fila ' . $i, BENCH_PAD, ' detalle sintetico'),
    ];
    return [
        'identity' => $identity,
        'opportunity' => $o,
        'confidence' => $c,
        'risk' => $r,
        'pareto_layer' => (string) $layer,
        'gates' => $gatesColumn,
        'profitability' => (string) json_encode($profitability, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES),
        'record_payload' => (string) json_encode($record, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES),
    ];
}

/** Minimal $wpdb surface used by summarize(): prefix, last_error, prepare, esc_like, get_var, get_results. */
final class BenchWpdb
{
    public string $prefix = 'wp_';
    public string $last_error = '';
    public int $rowsReturned = 0;

    public function __construct(private readonly int $n)
    {
    }

    public function prepare(string $query, mixed ...$args): string
    {
        return $query;
    }

    public function esc_like(string $text): string
    {
        return $text;
    }

    public function get_var(string $query): ?string
    {
        if (str_starts_with($query, 'SHOW TABLES LIKE')) {
            return $this->prefix . Store::TABLE_SUFFIX;
        }
        if (str_starts_with($query, 'SELECT COUNT(*)')) {
            return '1'; // one schema-invalid row -> full-table PHP fallback
        }
        throw new RuntimeException('Unexpected get_var: ' . $query);
    }

    /** @return list<array> */
    public function get_results(string $query, string $output = ARRAY_A): array
    {
        if (!str_starts_with($query, 'SELECT identity,opportunity,confidence,risk,pareto_layer,gates,profitability,record_payload')) {
            throw new RuntimeException('Unexpected get_results: ' . $query);
        }
        $rows = [];
        for ($i = 0; $i < $this->n; ++$i) {
            $rows[] = benchRow($i, $this->n);
        }
        $this->rowsReturned = count($rows);
        return $rows;
    }
}

/** @return array{n:int,rows_returned:int,peak_memory_bytes:int,wall_ms:float,decoded_rows:int} */
function benchMeasure(int $n): array
{
    $db = new BenchWpdb($n);
    $store = new Store($db);
    gc_collect_cycles();
    if (function_exists('memory_reset_peak_usage')) {
        memory_reset_peak_usage(); // PHP >= 8.2: per-N peak, not the previous run's
    }
    $baseline = memory_get_usage(true);
    $start = hrtime(true);
    $summary = $store->summarize();
    $wallMs = (hrtime(true) - $start) / 1e6;
    $peakBytes = max(0, memory_get_peak_usage(true) - $baseline);

    // Same code path as production: the fake returned every row and
    // summarize() reduced them with the expected counts.
    ck($db->rowsReturned === $n, 'fake SELECT returned every row');
    ck($summary['total_aptos_evaluated'] === $n, 'population = N');
    $apto = $n - intdiv($n + 9, 10); // every i%10===0 row has a NULL opportunity
    ck($summary['index_availability'] === ['O' => $apto, 'C' => $n, 'R' => $n], 'apto = non-null opportunity; C/R always present');
    $layers = [];
    for ($layer = 1; $layer <= 5; ++$layer) {
        $count = intdiv($n, 5) + (($n % 5) >= $layer ? 1 : 0);
        if ($count > 0) {
            $layers[$layer] = $count;
        }
    }
    ck($summary['layers'] === $layers, 'layers grouped 1..5');
    $valid = $n - 1; // the last row is the schema-invalid one
    $countResidue = static fn(int $r): int => intdiv($valid, 10) + ($valid % 10 > $r ? 1 : 0);
    ck($summary['gates'] === [
        'G1_fail' => 1, // only the record_payload fallback row
        'G2_fail' => $countResidue(7),
        'not_configured' => $countResidue(5),
    ], 'the single schema-invalid row took the record_payload fallback');

    $result = [
        'n' => $n,
        'rows_returned' => $db->rowsReturned,
        'peak_memory_bytes' => $peakBytes,
        'wall_ms' => round($wallMs, 3),
        'decoded_rows' => 1,
    ];
    unset($summary, $store, $db);
    gc_collect_cycles();
    return $result;
}

/** Runs one N in a fresh PHP process so memory_get_peak_usage(true) is a per-N peak. */
function benchRunIsolated(int $n): string
{
    $proc = proc_open(
        [PHP_BINARY, __FILE__, '--child', (string) $n],
        [1 => ['pipe', 'w'], 2 => ['pipe', 'w']],
        $pipes
    );
    if (!is_resource($proc)) {
        throw new RuntimeException('Could not spawn benchmark child process.');
    }
    $out = (string) stream_get_contents($pipes[1]);
    $err = (string) stream_get_contents($pipes[2]);
    fclose($pipes[1]);
    fclose($pipes[2]);
    $code = proc_close($proc);
    if ($code !== 0) {
        throw new RuntimeException('Benchmark child failed: ' . trim($err));
    }
    return trim($out);
}

$childN = null;
for ($i = 1; $i < count($argv); ++$i) {
    if ($argv[$i] === '--child' && isset($argv[$i + 1])) {
        $childN = (int) $argv[$i + 1];
    }
}
if ($childN !== null) {
    echo (string) json_encode(benchMeasure($childN), JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) . "\n";
    exit(0);
}

$probe = benchRow(1, 1000);
ck(strlen($probe['record_payload']) >= 1024 && strlen($probe['record_payload']) <= 2048,
    'record_payload is realistic (1-2 KiB): ' . strlen($probe['record_payload']));
echo 'scope=PHP-only synthetic, not SQL/DB: fake $wpdb returns N rows shaped like summarize()\'s fallback SELECT'
    . ' (record_payload ' . strlen($probe['record_payload']) . ' B/row; last row schema-invalid forces the fallback; decoded_rows=1)' . "\n";

foreach ([1000, 5000, 10000] as $n) {
    echo benchRunIsolated($n) . "\n";
}

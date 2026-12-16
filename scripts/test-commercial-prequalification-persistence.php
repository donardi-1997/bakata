<?php
declare(strict_types=1);

// Standalone persistence suite: no WordPress DB. In-memory fakes mirror the
// SessionCatalogPilot fake style; seams receive the same row shapes the
// production $wpdb implementations produce/consume.

$GLOBALS['ck_count'] = 0;
$GLOBALS['__prequal_options'] = [];
$GLOBALS['__prequal_hooks'] = [];
if (!function_exists('get_option')) {
    function get_option(string $option, mixed $default = false): mixed
    {
        return $GLOBALS['__prequal_options'][$option] ?? $default;
    }
}
if (!function_exists('update_option')) {
    function update_option(string $option, mixed $value, mixed $autoload = null): bool
    {
        $GLOBALS['__prequal_options'][$option] = $value;
        return true;
    }
}
if (!function_exists('add_action')) {
    function add_action(string $hook, mixed $callback, int $priority = 10): void
    {
        $GLOBALS['__prequal_hooks'][] = [$hook, $callback, $priority];
    }
}
require __DIR__ . '/../wp-content/plugins/bakata-core/src/Intelligence/CommercialPrequalification.php';
require __DIR__ . '/../wp-content/plugins/bakata-core/src/Intelligence/CommercialPrequalificationStore.php';

use Bakata\Core\Intelligence\CommercialPrequalification as Prequal;
use Bakata\Core\Intelligence\CommercialPrequalificationStore as Store;

const PREQUAL_T0 = 1796830000;

function ck(bool $ok, string $label = ''): void
{
    ++$GLOBALS['ck_count'];
    if (!$ok) {
        throw new RuntimeException('Assertion failed' . ($label !== '' ? ': ' . $label : ''));
    }
}

function obsAt(int $ts): string
{
    return gmdate('Y-m-d\TH:i:s', $ts) . '.000Z';
}

function identityFor(string $label): string
{
    return hash('sha256', 'prequal-persistence-' . $label);
}

function basePayload(array $over = []): array
{
    return array_merge([
        'external_id' => '96',
        'sku' => 'SKU-1',
        'title' => 'Producto ejemplo',
        'display_price' => 7000,
        'suggested_price' => 80000,
        'display_stock' => 50,
        'category' => 'Hogar, Camping',
        'warehouse' => 'Bodega central',
        'store' => 'Tienda uno',
        'supplier_store_id' => '1',
    ], $over);
}

function encodePayload(array $payload): string
{
    return (string) json_encode($payload, JSON_UNESCAPED_UNICODE);
}

function catalogRow(array $payload, string $observedAt, string $identity): array
{
    $encoded = encodePayload($payload);
    return [
        'identity' => $identity,
        'observed_at' => $observedAt,
        'digest' => hash('sha256', $encoded),
        'payload' => $encoded,
    ];
}

final class PrequalFakeCatalog
{
    /** @var list<array> every observation, latest selection applied on read */
    public array $observations = [];
    public ?int $crashOnLatestCall = null;
    public int $latestCalls = 0;

    public function add(array $row): void
    {
        $this->observations[] = $row;
    }

    /** @return list<array> latest row per identity, identity ASC */
    public function latestRows(): array
    {
        $byIdentity = [];
        foreach ($this->observations as $row) {
            $id = $row['identity'];
            if (!isset($byIdentity[$id]) || strcmp($row['observed_at'], $byIdentity[$id]['observed_at']) > 0) {
                $byIdentity[$id] = $row;
            }
        }
        ksort($byIdentity, SORT_STRING);
        return array_values($byIdentity);
    }

    public function latestChunk(?string $cursor, int $limit): array
    {
        ++$this->latestCalls;
        if ($this->crashOnLatestCall !== null && $this->latestCalls === $this->crashOnLatestCall) {
            throw new RuntimeException('Simulated crash');
        }
        $rows = [];
        foreach ($this->latestRows() as $row) {
            if ($cursor !== null && strcmp($row['identity'], $cursor) <= 0) {
                continue;
            }
            $rows[] = $row;
            if (count($rows) >= $limit) {
                break;
            }
        }
        return $rows;
    }
}

final class PrequalFakeResults
{
    /** @var array<string,array> identity => DB row */
    public array $rows = [];
    public ?array $checkpoint = null;
    public int $upsertCalls = 0;
    public int $checkpointSaves = 0;
    public int $now = PREQUAL_T0;
}

function decodedPayload(array $row): array
{
    if (is_array($row['payload'] ?? null)) {
        return $row['payload'];
    }
    $decoded = json_decode((string) ($row['payload'] ?? ''), true, 12);
    return is_array($decoded) ? $decoded : [];
}

function makeStore(PrequalFakeCatalog $catalog, PrequalFakeResults $results, ?array $config = null): Store
{
    return new Store(null, [
        'latestChunk' => static fn(?string $cursor, int $limit): array => $catalog->latestChunk($cursor, $limit),
        'loadExisting' => static function (array $identities) use ($results): array {
            $map = [];
            foreach ($identities as $identity) {
                if (isset($results->rows[$identity])) {
                    $map[$identity] = $results->rows[$identity];
                }
            }
            return $map;
        },
        'upsert' => static function (array $rows) use ($results): void {
            ++$results->upsertCalls;
            foreach ($rows as $row) {
                $results->rows[$row['identity']] = $row;
            }
        },
        'checkpointLoad' => static fn(): ?array => $results->checkpoint,
        'checkpointSave' => static function (array $checkpoint) use ($results): bool {
            $results->checkpoint = $checkpoint;
            ++$results->checkpointSaves;
            return true;
        },
        'duplicateCounts' => static function (array $chunkRows) use ($catalog): array {
            $pairCounts = [];
            foreach ($catalog->latestRows() as $row) {
                $payload = decodedPayload($row);
                $sku = trim((string) ($payload['sku'] ?? ''));
                if ($sku === '') {
                    continue;
                }
                $key = trim((string) ($payload['store'] ?? '')) . "\0" . $sku;
                $pairCounts[$key] = ($pairCounts[$key] ?? 0) + 1;
            }
            $map = [];
            foreach ($chunkRows as $row) {
                $payload = decodedPayload($row);
                $sku = trim((string) ($payload['sku'] ?? ''));
                $map[$row['identity']] = $sku === ''
                    ? 0
                    : ($pairCounts[trim((string) ($payload['store'] ?? '')) . "\0" . $sku] ?? 0);
            }
            return $map;
        },
        'resultRows' => static fn(): array => array_values($results->rows),
        'config' => $config ?? Prequal::defaultConfig(),
        'now' => static fn(): int => $results->now,
    ]);
}

function recordOf(array $dbRow): array
{
    $record = json_decode((string) $dbRow['record_payload'], true, 12);
    ck(is_array($record), 'record_payload decodes');
    return $record;
}

function codesOf(array $dbRow): array
{
    $codes = json_decode((string) $dbRow['reasons'], true, 12);
    ck(is_array($codes), 'reasons JSON decodes to a code list');
    return $codes;
}

// --- registration + pure schema SQL -----------------------------------------
Store::register();
ck($GLOBALS['__prequal_hooks'] === [
    ['wp_ajax_bakata_prequal_batch', [Store::class, 'ajaxBatch'], 10],
    ['admin_post_bakata_prequal_save_rules', [Store::class, 'saveRulesAdminPost'], 10],
], 'register() wires ajax + admin-post hooks only');
ck(Store::TABLE_SUFFIX === 'bakata_prequal_result_v1' && Store::CHECKPOINT_OPTION === 'bakata_prequal_checkpoint_v1');
ck(Store::AJAX_ACTION === 'bakata_prequal_batch' && Store::ADMIN_POST_ACTION === 'bakata_prequal_save_rules');

// Static wiring for the non-WP-CLI runner + WP-CLI catch site: the store
// constructor does not fall back to global $wpdb, so the runner must pass
// $GLOBALS['wpdb'] explicitly, and both catch sites must surface the
// exception class plus a sanitized, truncated message.
$runnerSource = (string) file_get_contents(__DIR__ . '/run-bakata-prequal-eval.php');
ck(str_contains($runnerSource, "CommercialPrequalificationStore(\$GLOBALS['wpdb'])"), 'runner passes $GLOBALS[wpdb] to the store');
ck(str_contains($runnerSource, "preg_replace('/[\\x00-\\x1F\\x7F]/', '', \$e->getMessage())") && str_contains($runnerSource, 'substr($message, 0, 300)'), 'runner catch prints sanitized, truncated exception message');
$storeSource = (string) file_get_contents(__DIR__ . '/../wp-content/plugins/bakata-core/src/Intelligence/CommercialPrequalificationStore.php');
ck(str_contains($storeSource, "'Commercial prequalification evaluation failed: ' . get_class(\$e) . ': ' . \$message"), 'WP-CLI catch prints exception class and sanitized message');
ck(str_contains($storeSource, "preg_replace('/[\\x00-\\x1F\\x7F]/', '', \$e->getMessage())") && str_contains($storeSource, 'substr($message, 0, 300)'), 'WP-CLI catch sanitizes and truncates the exception message');

$schema = Store::schemaSql('wp_bakata_prequal_result_v1', 'DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci');
foreach ([
    'identity CHAR(64) COLLATE utf8mb4_bin NOT NULL',
    'observed_at CHAR(24) COLLATE utf8mb4_bin NOT NULL',
    'digest CHAR(64) COLLATE utf8mb4_bin NOT NULL',
    'config_sha256 CHAR(64) COLLATE utf8mb4_bin NOT NULL',
    'status VARCHAR(24) NOT NULL',
    'reasons JSON NOT NULL',
    'primary_reason VARCHAR(32) NULL',
    'category VARCHAR(512) NULL',
    'category_key CHAR(64) COLLATE utf8mb4_bin NULL',
    'provider_key VARCHAR(64) NULL',
    'rules_version VARCHAR(32) NOT NULL',
    'evaluated_at BIGINT UNSIGNED NOT NULL',
    'record_payload LONGTEXT NOT NULL',
    'PRIMARY KEY (identity)',
    'KEY status_rules_evaluated (status, rules_version, evaluated_at)',
    'KEY status_category (status, category_key)',
    'KEY status_provider (status, provider_key)',
    'KEY status_primary_reason (status, primary_reason)',
    ') ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci',
] as $needle) {
    ck(str_contains($schema, $needle), 'schema contains: ' . $needle);
}
ck(!str_contains($schema, 'CHARACTER SET ascii'), 'schemaSql contains no CHARACTER SET ascii (pure table-default charset)');
ck(substr_count($schema, 'COLLATE utf8mb4_bin') === 5, 'schemaSql hash columns carry COLLATE utf8mb4_bin');
ck(substr_count($schema, 'CHARACTER SET') === 1, 'schemaSql pins CHARACTER SET only in the table-default suffix (no per-column CHARACTER SET)');
// $charsetCollate is deprecated/ignored: the pinned utf8mb4 suffix always wins.
ck(Store::schemaSql('wp_bakata_prequal_result_v1') === $schema, 'schemaSql() without collate pins the same utf8mb4 suffix');
ck(Store::schemaSql('wp_bakata_prequal_result_v1', 'DEFAULT CHARACTER SET ascii COLLATE ascii_general_ci') === $schema, 'schemaSql ignores a legacy/ascii $charsetCollate argument');
ck(Store::schemaSql('wp_bakata_prequal_result_v1', 'nonsense value') === $schema, 'schemaSql ignores any $charsetCollate argument');
$badTable = false;
try {
    Store::schemaSql('bad;table');
} catch (InvalidArgumentException) {
    $badTable = true;
}
ck($badTable, 'schemaSql rejects a non-identifier table name');
$badSeam = false;
try {
    new Store(null, ['bogusSeam' => static fn(): array => []]);
} catch (InvalidArgumentException) {
    $badSeam = true;
}
ck($badSeam, 'constructor rejects unknown seam keys');
echo "schema + registration PASS\n";

// --- first run, idempotence, anomalies, newer observation, config change ---
$catalog = new PrequalFakeCatalog();
$results = new PrequalFakeResults();
$idA = identityFor('a');
$idB = identityFor('b');
$idC = identityFor('c');
$idD = identityFor('d');
$obs = obsAt(PREQUAL_T0 - 3600);
$catalog->add(catalogRow(basePayload(), $obs, $idA));
$catalog->add(catalogRow(basePayload(['external_id' => '97', 'sku' => 'SKU-2', 'display_stock' => 0]), $obs, $idB));
$catalog->add(catalogRow(basePayload(['external_id' => '98', 'sku' => 'SKU-3', 'display_stock' => 5]), $obs, $idC));
$catalog->add(catalogRow(basePayload(['external_id' => '99', 'sku' => 'SKU-4', 'display_price' => null]), $obs, $idD));
$store = makeStore($catalog, $results);

$run = $store->runAll(2);
ck($run === ['scanned' => 4, 'changed' => 4, 'skipped' => 0, 'anomalies' => 0, 'evaluated_at' => PREQUAL_T0, 'done' => true, 'batches' => 2], 'first runAll evaluates all in 2 batches');
ck(count($results->rows) === 4);
ck($results->rows[$idA]['status'] === 'apto' && codesOf($results->rows[$idA]) === [] && $results->rows[$idA]['primary_reason'] === null);
ck($results->rows[$idB]['status'] === 'descartado_temporal' && codesOf($results->rows[$idB]) === ['stock_cero'] && $results->rows[$idB]['primary_reason'] === 'stock_cero');
ck($results->rows[$idC]['status'] === 'en_observacion' && codesOf($results->rows[$idC]) === ['stock_bajo']);
ck($results->rows[$idD]['status'] === 'en_observacion' && codesOf($results->rows[$idD]) === ['precio_mostrado_ausente']);
ck($results->rows[$idA]['category'] === 'Hogar, Camping');
ck($results->rows[$idA]['category_key'] === hash('sha256', 'hogar,camping'), 'category_key is sha256 of lower trimmed joined categories');
ck($results->rows[$idA]['provider_key'] === '1', 'provider_key prefers supplier_store_id');
ck($results->rows[$idA]['observed_at'] === $obs && $results->rows[$idA]['rules_version'] === 'prequal-1.1.0');
ck($results->rows[$idA]['config_sha256'] === Prequal::configSha256(Prequal::defaultConfig()));
$recordA = recordOf($results->rows[$idA]);
ck($recordA['commercial_authorized'] === false && $recordA['evaluated_at'] === PREQUAL_T0 && $recordA['status'] === 'apto');
ck($recordA['data_ref']['payload_sha256'] === $results->rows[$idA]['digest']);
ck($results->checkpoint !== null && $results->checkpoint['cursor'] === null && $results->checkpoint['done'] === true, 'finished run clears the cursor');
echo "first run PASS\n";

$snapshot = $results->rows;
$upsertsBefore = $results->upsertCalls;
$run2 = $store->runAll(2);
ck($run2['scanned'] === 4 && $run2['changed'] === 0 && $run2['skipped'] === 4 && $run2['anomalies'] === 0 && $run2['done'] === true, 'second identical run is a no-op');
ck($results->rows === $snapshot, 'idempotent run leaves every row byte-identical');
ck($results->upsertCalls === $upsertsBefore, 'idempotent run performs no upserts');
echo "idempotence PASS\n";

// Digest integrity: tamper the payload but keep the stored digest.
$indexA = null;
foreach ($catalog->observations as $i => $row) {
    if ($row['identity'] === $idA) {
        $indexA = $i;
        break;
    }
}
ck($indexA !== null);
$originalA = $catalog->observations[$indexA];
$tamperedPayload = decodedPayload($originalA);
$tamperedPayload['title'] = 'Titulo alterado';
$tampered = $originalA;
$tampered['payload'] = encodePayload($tamperedPayload);
$catalog->observations[$indexA] = $tampered;
$run3 = $store->runAll();
ck($run3['scanned'] === 4 && $run3['changed'] === 0 && $run3['skipped'] === 3 && $run3['anomalies'] === 1, 'payload/digest mismatch at same observed_at is an anomaly');
ck($results->rows[$idA] === $snapshot[$idA], 'anomaly row is never overwritten blindly');
ck($results->rows[$idA]['evaluated_at'] === PREQUAL_T0, 'anomaly leaves evaluated_at unchanged');
// Same slot, digest correctly updated to the new payload: still conflicting evidence.
$tampered['digest'] = hash('sha256', $tampered['payload']);
$catalog->observations[$indexA] = $tampered;
$run3b = $store->runAll();
ck($run3b['anomalies'] === 1 && $run3b['changed'] === 0 && $results->rows[$idA] === $snapshot[$idA], 'digest change at same observed_at is an anomaly');
$catalog->observations[$indexA] = $originalA;
$run3c = $store->runAll();
ck($run3c['anomalies'] === 0 && $run3c['skipped'] === 4 && $run3c['changed'] === 0, 'restored observation skips again');
echo "digest anomaly PASS\n";

// Newer observed_at re-evaluates only that identity.
$results->now = PREQUAL_T0 + 600;
$catalog->add(catalogRow(
    basePayload(['external_id' => '97', 'sku' => 'SKU-2', 'display_stock' => 50]),
    obsAt(PREQUAL_T0 - 1800), $idB));
$run4 = $store->runAll();
ck($run4['scanned'] === 4 && $run4['changed'] === 1 && $run4['skipped'] === 3);
ck($results->rows[$idB]['status'] === 'apto' && $results->rows[$idB]['evaluated_at'] === PREQUAL_T0 + 600);
ck($results->rows[$idA]['evaluated_at'] === PREQUAL_T0, 'unchanged rows keep their evaluated_at');
echo "newer observation PASS\n";

// Config change (same rules_version, different sha) re-evaluates all.
$results->now = PREQUAL_T0 + 1200;
$customCfg = Prequal::defaultConfig();
$customCfg['thresholds']['min_stock'] = 5;
$run5 = makeStore($catalog, $results, $customCfg)->runAll();
ck($run5['scanned'] === 4 && $run5['changed'] === 4 && $run5['skipped'] === 0, 'config_sha256 change re-evaluates all');
foreach ($results->rows as $row) {
    ck($row['evaluated_at'] === PREQUAL_T0 + 1200 && $row['config_sha256'] === Prequal::configSha256($customCfg));
}
ck($results->rows[$idC]['status'] === 'apto', 'stock 5 is apto under min_stock=5');
echo "config change PASS\n";

// --- checkpoint resume after a simulated crash mid-runAll -------------------
$catalog = new PrequalFakeCatalog();
$results = new PrequalFakeResults();
$resumeIds = [];
for ($i = 1; $i <= 5; ++$i) {
    $id = identityFor('resume-' . $i);
    $resumeIds[] = $id;
    $catalog->add(catalogRow(basePayload(['external_id' => (string) (200 + $i), 'sku' => 'SKU-R' . $i]), $obs, $id));
}
$sortedResume = $resumeIds;
sort($sortedResume, SORT_STRING);
$catalog->crashOnLatestCall = 2; // batch 1 (2 rows) checkpoints, batch 2 read crashes
$crashed = false;
try {
    makeStore($catalog, $results)->runAll(2);
} catch (RuntimeException $e) {
    $crashed = $e->getMessage() === 'Simulated crash';
}
ck($crashed, 'mid-run crash propagates');
ck(count($results->rows) === 2 && $results->checkpointSaves === 1 && $results->upsertCalls === 1, 'only batch 1 persisted before the crash');
ck($results->checkpoint !== null && $results->checkpoint['done'] === false && $results->checkpoint['cursor'] === $sortedResume[1], 'checkpoint holds the batch-1 cursor');
$catalog->crashOnLatestCall = null;
$runResume = makeStore($catalog, $results)->runAll(2);
ck($runResume['scanned'] === 3 && $runResume['changed'] === 3 && $runResume['skipped'] === 0 && $runResume['batches'] === 2 && $runResume['done'] === true, 'restart resumes from the checkpoint');
ck(count($results->rows) === 5, 'resume completes without duplicate identities');
$storedIds = array_keys($results->rows);
sort($storedIds, SORT_STRING);
ck($storedIds === $sortedResume);
ck($results->checkpoint['cursor'] === null && $results->checkpoint['done'] === true);
echo "checkpoint resume PASS\n";

// --- duplicate-SKU batch context reaches the engine -------------------------
$catalog = new PrequalFakeCatalog();
$results = new PrequalFakeResults();
$dupStore = makeStore($catalog, $results);
$dupIds = [];
for ($i = 1; $i <= 3; ++$i) {
    $id = identityFor('dup-' . $i);
    $dupIds[] = $id;
    $catalog->add(catalogRow(basePayload(['external_id' => (string) (300 + $i), 'sku' => 'DUP-SKU']), $obs, $id));
}
$emptySkuId = identityFor('dup-empty');
$catalog->add(catalogRow(basePayload(['external_id' => '399', 'sku' => '']), $obs, $emptySkuId));
$runDup = $dupStore->runAll();
ck($runDup['changed'] === 4 && $runDup['anomalies'] === 0);
foreach ($dupIds as $id) {
    ck($results->rows[$id]['status'] === 'en_observacion');
    ck(codesOf($results->rows[$id]) === ['sku_duplicado_sospechoso'], 'duplicate observation reason fires');
    ck(recordOf($results->rows[$id])['batch_context'] === ['sku_duplicate_count' => 3]);
}
ck(!in_array('sku_duplicado_sospechoso', codesOf($results->rows[$emptySkuId]), true), 'empty SKU never fires the duplicate rule');
ck(in_array('sku_ausente', codesOf($results->rows[$emptySkuId]), true));
// Duplicate context also flows into simulation.
$dupSim = $dupStore->simulateCandidate(Prequal::defaultConfig(), PREQUAL_T0);
ck($dupSim['valid'] === true && $dupSim['counts_by_reason']['sku_duplicado_sospechoso'] === 3, 'simulation receives duplicate context');
echo "duplicate context PASS\n";

// --- aggregates over the fake store -----------------------------------------
$catalog = new PrequalFakeCatalog();
$results = new PrequalFakeResults();
$aggStore = makeStore($catalog, $results);
$aggApto1 = identityFor('agg-1');
$aggApto2 = identityFor('agg-2');
$aggObs = identityFor('agg-3');
$aggDesc = identityFor('agg-4');
$catalog->add(catalogRow(basePayload(['external_id' => '301', 'sku' => 'AGG-1']), $obs, $aggApto1));
$catalog->add(catalogRow(basePayload(['external_id' => '302', 'sku' => 'AGG-2']), $obs, $aggApto2));
$catalog->add(catalogRow(basePayload(['external_id' => '303', 'sku' => 'AGG-3', 'display_stock' => 5, 'category' => 'Hogar', 'supplier_store_id' => '']), $obs, $aggObs));
$catalog->add(catalogRow(basePayload(['external_id' => '304', 'sku' => 'AGG-4', 'display_stock' => 0, 'category' => 'Camping', 'supplier_store_id' => '2']), $obs, $aggDesc));
ck($aggStore->runAll()['changed'] === 4);

ck($aggStore->countsByStatus() === ['apto' => 2, 'en_observacion' => 1, 'descartado_temporal' => 1]);
ck($aggStore->countsByStatus('prequal-1.1.0') === ['apto' => 2, 'en_observacion' => 1, 'descartado_temporal' => 1]);
ck($aggStore->countsByStatus('prequal-9.9.9') === ['apto' => 0, 'en_observacion' => 0, 'descartado_temporal' => 0], 'unknown rules version counts zero');
ck($aggStore->countsByPrimaryReason('en_observacion') === ['stock_bajo' => 1]);
ck($aggStore->countsByPrimaryReason() === ['' => 2, 'stock_bajo' => 1, 'stock_cero' => 1], 'apto rows group under the empty primary reason');
ck($aggStore->countsByCategory('apto') === [[
    'category_key' => hash('sha256', 'hogar,camping'),
    'category' => 'Hogar, Camping',
    'count' => 2,
]]);
ck($aggStore->countsByCategory('en_observacion') === [[
    'category_key' => hash('sha256', 'hogar'),
    'category' => 'Hogar',
    'count' => 1,
]]);

$sortedApto = [$aggApto1, $aggApto2];
sort($sortedApto, SORT_STRING);
$page1 = $aggStore->listByStatus('apto', null, null, null, 1);
ck(count($page1) === 1 && $page1[0]['identity'] === $sortedApto[0], 'listByStatus keyset page 1');
$page2 = $aggStore->listByStatus('apto', null, null, $sortedApto[0], 1);
ck(count($page2) === 1 && $page2[0]['identity'] === $sortedApto[1], 'listByStatus keyset page 2');
ck(count($aggStore->listByStatus('apto', hash('sha256', 'hogar,camping'))) === 2);
ck(count($aggStore->listByStatus('apto', hash('sha256', 'hogar'))) === 0);
ck(count($aggStore->listByStatus('apto', null, '1')) === 2);
$fallbackProvider = $aggStore->listByStatus('en_observacion', null, 'Tienda uno');
ck(count($fallbackProvider) === 1 && $fallbackProvider[0]['identity'] === $aggObs, 'provider_key falls back to store');
ck($results->rows[$aggObs]['provider_key'] === 'Tienda uno');
ck($aggStore->getResult($aggApto1)['status'] === 'apto');
ck($aggStore->getResult(hash('sha256', 'prequal-persistence-unknown')) === null);
ck($aggStore->getResult($aggApto1, 'prequal-9.9.9') === null, 'getResult filters by rules version');
$badStatus = false;
try {
    $aggStore->listByStatus('bogus');
} catch (InvalidArgumentException) {
    $badStatus = true;
}
ck($badStatus, 'listByStatus rejects an unknown status');
echo "aggregates PASS\n";

// --- simulation writes nothing ----------------------------------------------
$snapshot = $results->rows;
$checkpointSnapshot = $results->checkpoint;
$upsertsBefore = $results->upsertCalls;
$savesBefore = $results->checkpointSaves;
$strictCfg = Prequal::defaultConfig();
$strictCfg['thresholds']['min_stock'] = 100;
$sim = $aggStore->simulateCandidate($strictCfg, PREQUAL_T0);
ck($sim['valid'] === true);
ck($sim['counts_by_status'] === ['apto' => 0, 'en_observacion' => 3, 'descartado_temporal' => 1]);
ck($sim['counts_by_reason']['stock_bajo'] === 3 && $sim['counts_by_reason']['stock_cero'] === 1);
ck($sim['apto_identities'] === []);
ck($sim['config_sha256'] === Prequal::configSha256($strictCfg) && $sim['rules_version'] === 'prequal-1.1.0');
ck($results->rows === $snapshot && $results->checkpoint === $checkpointSnapshot, 'simulateCandidate writes no rows and no checkpoint');
ck($results->upsertCalls === $upsertsBefore && $results->checkpointSaves === $savesBefore);

$simInvalid = $aggStore->simulateCandidate(['bogus' => 1], PREQUAL_T0);
ck($simInvalid['valid'] === false && $simInvalid['config_sha256'] === null && $simInvalid['rules_version'] === null);
ck($simInvalid['counts_by_status'] === ['apto' => 0, 'en_observacion' => 0, 'descartado_temporal' => 0]);
ck($simInvalid['apto_identities'] === []);
ck($results->rows === $snapshot && $results->checkpoint === $checkpointSnapshot, 'invalid simulation also writes nothing');
echo "simulate PASS\n";

// --- saveConfig against stubbed options (last: mutates the option stub) -----
$GLOBALS['__prequal_options'] = [Prequal::OPTION => json_encode(Prequal::defaultConfig())];
$plain = new Store(null);
$customSave = Prequal::defaultConfig();
$customSave['thresholds']['min_stock'] = 5;
ck($plain->saveConfig($customSave) === true, 'valid config saves');
ck($GLOBALS['__prequal_options'][Prequal::OPTION] === json_encode(Prequal::validateConfig($customSave), JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES), 'saved JSON is the canonical validated config');
ck(Prequal::validateConfig(json_decode($GLOBALS['__prequal_options'][Prequal::OPTION], true, 12)) === $customSave);
$storedBefore = $GLOBALS['__prequal_options'][Prequal::OPTION];
ck($plain->saveConfig(['bogus' => 1]) === false, 'invalid config is rejected');
ck($GLOBALS['__prequal_options'][Prequal::OPTION] === $storedBefore, 'invalid save leaves the option unchanged');
$badType = $customSave;
$badType['thresholds']['min_stock'] = '5';
ck($plain->saveConfig($badType) === false && $GLOBALS['__prequal_options'][Prequal::OPTION] === $storedBefore, 'type-invalid config is rejected untouched');
echo "saveConfig PASS\n";

// --- install() against a fake $wpdb (CREATE only when the table is absent) --
if (!defined('ARRAY_A')) {
    define('ARRAY_A', 'ARRAY_A');
}
if (!function_exists('current_user_can')) {
    function current_user_can(string $capability): bool
    {
        return $capability === 'manage_options';
    }
}

final class PrequalFakeWpdb
{
    public string $prefix = 'wp_';
    public string $last_error = '';
    // check_current_query is intentionally NOT a declared property:
    // accesses route through __get/__set. This fake RECORDS AND APPLIES
    // writes (needed for test setup/assertions) — unlike real wpdb,
    // whose __set ignores writes to this flag. Assertions below prove
    // production code never assigns it at all.
    private bool $checkCurrentQueryValue = true;
    /** @var list<mixed> every value assigned to check_current_query via __set. */
    public array $checkCurrentQuerySets = [];
    /** @var list<bool> check_current_query observed at each query() call. */
    public array $checkCurrentQueryInQuery = [];

    public function __get(string $name): mixed
    {
        if ($name === 'check_current_query') {
            return $this->checkCurrentQueryValue;
        }
        return null;
    }

    public function __set(string $name, mixed $value): void
    {
        if ($name === 'check_current_query') {
            $this->checkCurrentQuerySets[] = $value;
            $this->checkCurrentQueryValue = (bool) $value;
            return;
        }
        $this->$name = $value;
    }

    public function __isset(string $name): bool
    {
        return $name === 'check_current_query';
    }

    /** Clears the assignment recorder (for test-side setup writes). */
    public function resetCheckCurrentQuerySets(): void
    {
        $this->checkCurrentQuerySets = [];
    }
    /** When true, query() throws instead of returning. */
    public bool $throwOnQuery = false;
    /** When > 0, the Nth query() call (1-based) fails with $forcedLastError. */
    public int $failOnQueryNumber = 0;
    public string $forcedLastError = '';
    /** @var list<string> SQL passed to query() (the DDL path install() uses). */
    public array $queries = [];
    /** @var list<string> */
    public array $columns;
    /** @var list<array{Key_name:string,Seq_in_index:int,Column_name:string,Non_unique:int,Sub_part:?int}> */
    public array $indexRows;
    /** When true, metadata reads (information_schema / SHOW CREATE) fail. */
    public bool $metadataFails = false;
    /** When true, SHOW COLUMNS fails the way real wpdb does ([] + last_error). */
    public bool $columnsMetadataFails = false;
    /** @var list<array>|null Override for information_schema.COLUMNS rows. */
    public ?array $columnDefinitions = null;
    /** Override for the SHOW CREATE TABLE sql; null means the exact MariaDB shape. */
    public ?string $createTableSql = null;

    public function __construct(
        public bool $tableExists,
        ?array $columns = null,
        ?array $indexRows = null,
        public string $engine = 'InnoDB',
    ) {
        $this->columns = $columns ?? self::exactColumns();
        $this->indexRows = $indexRows ?? self::exactIndexRows();
    }

    /** @return list<string> */
    public static function exactColumns(): array
    {
        return [
            'identity', 'observed_at', 'digest', 'config_sha256', 'status', 'reasons',
            'primary_reason', 'category', 'category_key', 'provider_key', 'rules_version',
            'evaluated_at', 'record_payload',
        ];
    }

    /** @return list<array{Key_name:string,Seq_in_index:int,Column_name:string,Non_unique:int,Sub_part:?int}> */
    public static function exactIndexRows(): array
    {
        $rows = [];
        foreach ([
            'PRIMARY' => ['identity'],
            'status_rules_evaluated' => ['status', 'rules_version', 'evaluated_at'],
            'status_category' => ['status', 'category_key'],
            'status_provider' => ['status', 'provider_key'],
            'status_primary_reason' => ['status', 'primary_reason'],
        ] as $name => $cols) {
            foreach ($cols as $i => $col) {
                $rows[] = [
                    'Key_name' => $name, 'Seq_in_index' => $i + 1, 'Column_name' => $col,
                    'Non_unique' => $name === 'PRIMARY' ? 0 : 1, 'Sub_part' => null,
                ];
            }
        }
        return $rows;
    }

    /**
     * Exact information_schema.COLUMNS rows for the pinned schema, in
     * the MariaDB representation (reasons = longtext + json_valid CHECK).
     *
     * @return list<array{COLUMN_NAME:string,ORDINAL_POSITION:int,COLUMN_TYPE:string,DATA_TYPE:string,IS_NULLABLE:string,CHARACTER_SET_NAME:?string,COLLATION_NAME:?string}>
     */
    public static function exactColumnDefinitions(): array
    {
        $defs = [
            // name, COLUMN_TYPE, DATA_TYPE, IS_NULLABLE, CHARACTER_SET_NAME, COLLATION_NAME
            ['identity', 'char(64)', 'char', 'NO', 'utf8mb4', 'utf8mb4_bin'],
            ['observed_at', 'char(24)', 'char', 'NO', 'utf8mb4', 'utf8mb4_bin'],
            ['digest', 'char(64)', 'char', 'NO', 'utf8mb4', 'utf8mb4_bin'],
            ['config_sha256', 'char(64)', 'char', 'NO', 'utf8mb4', 'utf8mb4_bin'],
            ['status', 'varchar(24)', 'varchar', 'NO', 'utf8mb4', 'utf8mb4_unicode_ci'],
            ['reasons', 'longtext', 'longtext', 'NO', 'utf8mb4', 'utf8mb4_bin'],
            ['primary_reason', 'varchar(32)', 'varchar', 'YES', 'utf8mb4', 'utf8mb4_unicode_ci'],
            ['category', 'varchar(512)', 'varchar', 'YES', 'utf8mb4', 'utf8mb4_unicode_ci'],
            ['category_key', 'char(64)', 'char', 'YES', 'utf8mb4', 'utf8mb4_bin'],
            ['provider_key', 'varchar(64)', 'varchar', 'YES', 'utf8mb4', 'utf8mb4_unicode_ci'],
            ['rules_version', 'varchar(32)', 'varchar', 'NO', 'utf8mb4', 'utf8mb4_unicode_ci'],
            ['evaluated_at', 'bigint unsigned', 'bigint', 'NO', null, null],
            ['record_payload', 'longtext', 'longtext', 'NO', 'utf8mb4', 'utf8mb4_unicode_ci'],
        ];
        $rows = [];
        foreach ($defs as $i => [$name, $type, $dataType, $nullable, $charset, $collation]) {
            $rows[] = [
                'COLUMN_NAME' => $name, 'ORDINAL_POSITION' => $i + 1, 'COLUMN_TYPE' => $type,
                'DATA_TYPE' => $dataType, 'IS_NULLABLE' => $nullable,
                'CHARACTER_SET_NAME' => $charset, 'COLLATION_NAME' => $collation,
            ];
        }
        return $rows;
    }

    public static function exactCreateTableSql(): string
    {
        return "CREATE TABLE `wp_bakata_prequal_result_v1` (\n"
            . "  `identity` char(64) COLLATE utf8mb4_bin NOT NULL,\n"
            . "  `reasons` longtext NOT NULL CHECK (json_valid(`reasons`)),\n"
            . "  `record_payload` longtext NOT NULL\n"
            . ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci";
    }

    public function get_charset_collate(): string
    {
        return 'DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci';
    }

    public function esc_like(string $text): string
    {
        return addcslashes($text, '%_\\');
    }

    public function prepare(string $query, mixed ...$args): string
    {
        $index = 0;
        $prepared = preg_replace_callback(
            '/%([sdf]|%)/',
            static function (array $m) use ($args, &$index): string {
                if ($m[1] === '%') {
                    return '%';
                }
                $arg = $args[$index++] ?? '';
                return match ($m[1]) {
                    'd' => (string) (int) $arg,
                    'f' => (string) (float) $arg,
                    default => "'" . str_replace("'", "\\'", (string) $arg) . "'",
                };
            },
            $query,
        );
        return is_string($prepared) ? $prepared : $query;
    }

    public function query(string $query): int|false
    {
        $this->checkCurrentQueryInQuery[] = $this->check_current_query;
        $this->queries[] = $query;
        if ($this->throwOnQuery) {
            throw new RuntimeException('Simulated query exception');
        }
        if ($this->failOnQueryNumber > 0 && count($this->queries) === $this->failOnQueryNumber) {
            $this->last_error = $this->forcedLastError;
            return false;
        }
        $this->last_error = '';
        if (str_contains($query, 'CREATE TABLE')) {
            $this->tableExists = true;
        }
        return 1;
    }

    /** @return list<string> INSERT statements passed to query(). */
    public function upsertQueries(): array
    {
        return array_values(array_filter(
            $this->queries,
            static fn(string $q): bool => str_contains($q, 'INSERT INTO')));
    }

    public function get_var(string $query): ?string
    {
        $this->last_error = '';
        if (str_contains($query, 'SHOW TABLES LIKE')) {
            return $this->tableExists ? $this->resultTable() : null;
        }
        return null;
    }

    public function get_row(string $query, mixed $output = null): ?array
    {
        if (str_contains($query, 'SHOW CREATE TABLE')) {
            if ($this->metadataFails) {
                $this->last_error = 'Simulated metadata failure';
                return null;
            }
            $this->last_error = '';
            return ['Table' => $this->resultTable(), 'Create Table' => $this->createTableSql ?? self::exactCreateTableSql()];
        }
        if (str_contains($query, 'SHOW TABLE STATUS')) {
            $this->last_error = '';
            return ['Name' => $this->resultTable(), 'Engine' => $this->engine];
        }
        $this->last_error = '';
        return null;
    }

    public function get_results(string $query, mixed $output = null): ?array
    {
        if (stripos($query, 'information_schema.COLUMNS') !== false) {
            if ($this->metadataFails) {
                $this->last_error = 'Simulated metadata failure';
                return null;
            }
            $this->last_error = '';
            return $this->columnDefinitions ?? self::exactColumnDefinitions();
        }
        if (str_contains($query, 'SHOW COLUMNS FROM')) {
            if ($this->columnsMetadataFails) {
                $this->last_error = 'Simulated columns failure';
                return [];
            }
            $this->last_error = '';
            return array_map(static fn(string $field): array => ['Field' => $field], $this->columns);
        }
        if (str_contains($query, 'SHOW INDEX FROM')) {
            $this->last_error = '';
            return $this->indexRows;
        }
        $this->last_error = '';
        return null;
    }

    public function createCount(): int
    {
        return count(array_filter(
            $this->queries,
            static fn(string $q): bool => str_contains($q, 'CREATE TABLE')));
    }

    private function resultTable(): string
    {
        return $this->prefix . Store::TABLE_SUFFIX;
    }
}

$existingDb = new PrequalFakeWpdb(true);
(new Store($existingDb))->install();
ck($existingDb->createCount() === 0, 'install() issues no CREATE when the table already exists');

$mismatchDb = new PrequalFakeWpdb(true, ['identity', 'bogus_column']);
$mismatchMessage = null;
try {
    (new Store($mismatchDb))->install();
} catch (RuntimeException $e) {
    $mismatchMessage = $e->getMessage();
}
ck($mismatchMessage === 'Incompatible prequalification schema.', 'install() fails closed on an incompatible pre-existing schema');
ck($mismatchDb->createCount() === 0, 'install() issues no CREATE for an incompatible pre-existing table');

$absentDb = new PrequalFakeWpdb(false);
(new Store($absentDb))->install();
ck($absentDb->createCount() === 1, 'install() issues CREATE exactly once when the table is absent');
ck(str_contains($absentDb->queries[0] ?? '', 'CREATE TABLE IF NOT EXISTS `wp_bakata_prequal_result_v1`'), 'absent-table CREATE targets the result table');
ck(str_contains($absentDb->queries[0] ?? '', ') ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci'), 'absent-table CREATE pins the utf8mb4 table default (no $wpdb collate)');
ck($absentDb->checkCurrentQueryInQuery === [true], 'install() CREATE stays checked (no check_current_query bypass)');
ck($absentDb->check_current_query === true && $absentDb->checkCurrentQuerySets === [], 'install() never assigns check_current_query');

// --- install() verification v2: charset mismatch (legacy mixed table) -------
$charsetDb = new PrequalFakeWpdb(true);
$charsetDefs = PrequalFakeWpdb::exactColumnDefinitions();
foreach ($charsetDefs as &$def) {
    if ($def['COLUMN_NAME'] === 'status') {
        $def['CHARACTER_SET_NAME'] = 'ascii';
        $def['COLLATION_NAME'] = 'ascii_general_ci';
    }
}
unset($def);
$charsetDb->columnDefinitions = $charsetDefs;
$charsetMessage = null;
try {
    (new Store($charsetDb))->install();
} catch (RuntimeException $e) {
    $charsetMessage = $e->getMessage();
}
ck($charsetMessage === 'Incompatible prequalification schema: charset mismatch.', 'legacy mixed-charset table fails verification with the distinct charset message');
ck($charsetDb->createCount() === 0, 'charset mismatch issues no CREATE');

// --- install() verification v2: metadata failure is a distinct message ------
$metadataDb = new PrequalFakeWpdb(true);
$metadataDb->metadataFails = true;
$metadataMessage = null;
try {
    (new Store($metadataDb))->install();
} catch (RuntimeException $e) {
    $metadataMessage = $e->getMessage();
}
ck($metadataMessage === 'Prequalification schema metadata read failed.', 'metadata query failure throws the distinct metadata message');
ck($metadataMessage !== 'Incompatible prequalification schema.', 'metadata failure is not conflated with an incompatible schema');

// --- install() verification v2: reasons JSON definition ---------------------
$reasonsDb = new PrequalFakeWpdb(true);
$reasonsDb->createTableSql = "CREATE TABLE `wp_bakata_prequal_result_v1` (`reasons` longtext NOT NULL) ENGINE=InnoDB";
$reasonsMessage = null;
try {
    (new Store($reasonsDb))->install();
} catch (RuntimeException $e) {
    $reasonsMessage = $e->getMessage();
}
ck($reasonsMessage === 'Incompatible prequalification schema: reasons JSON definition mismatch.', 'longtext reasons without json_valid CHECK fails with the distinct reasons message');

// --- install() verification v2: index uniqueness / prefix length ------------
$indexDb = new PrequalFakeWpdb(true);
$badIndexRows = PrequalFakeWpdb::exactIndexRows();
$badIndexRows[1]['Sub_part'] = 24;
$indexDb->indexRows = $badIndexRows;
$indexMessage = null;
try {
    (new Store($indexDb))->install();
} catch (RuntimeException $e) {
    $indexMessage = $e->getMessage();
}
ck($indexMessage === 'Incompatible prequalification schema.', 'index prefix length (Sub_part not null) fails closed as incompatible');

// --- install() verification v2: unexpected UNIQUE index rejected ------------
// prodUpsert relies on ON DUPLICATE KEY UPDATE firing on the identity PK;
// an accidental extra UNIQUE key could update another identity's row.
$uniqueDb = new PrequalFakeWpdb(true);
$uniqueIndexRows = PrequalFakeWpdb::exactIndexRows();
$uniqueIndexRows[] = ['Key_name' => 'bogus_unique', 'Seq_in_index' => 1, 'Column_name' => 'sku', 'Non_unique' => 0, 'Sub_part' => null];
$uniqueDb->indexRows = $uniqueIndexRows;
$uniqueMessage = null;
try {
    (new Store($uniqueDb))->install();
} catch (RuntimeException $e) {
    $uniqueMessage = $e->getMessage();
}
ck($uniqueMessage === 'Incompatible prequalification schema: unexpected unique index.', 'unexpected UNIQUE index fails closed with its distinct message');
ck($uniqueDb->createCount() === 0, 'unexpected unique index issues no CREATE');

// --- install() verification v2: expected index with wrong uniqueness --------
$nonUniqueDb = new PrequalFakeWpdb(true);
$wrongUniqueRows = PrequalFakeWpdb::exactIndexRows();
foreach ($wrongUniqueRows as &$idxRow) {
    if (($idxRow['Key_name'] ?? '') === 'status_category') {
        $idxRow['Non_unique'] = 0;
    }
}
unset($idxRow);
$nonUniqueDb->indexRows = $wrongUniqueRows;
$nonUniqueMessage = null;
try {
    (new Store($nonUniqueDb))->install();
} catch (RuntimeException $e) {
    $nonUniqueMessage = $e->getMessage();
}
ck($nonUniqueMessage === 'Incompatible prequalification schema.', 'expected index with wrong uniqueness fails closed as incompatible');

// --- install() verification v2: extra NON-unique index tolerated ------------
$extraDb = new PrequalFakeWpdb(true);
$extraIndexRows = PrequalFakeWpdb::exactIndexRows();
$extraIndexRows[] = ['Key_name' => 'extra_lookup', 'Seq_in_index' => 1, 'Column_name' => 'status', 'Non_unique' => 1, 'Sub_part' => null];
$extraDb->indexRows = $extraIndexRows;
$extraThrew = false;
try {
    (new Store($extraDb))->install();
} catch (RuntimeException) {
    $extraThrew = true;
}
ck(!$extraThrew && $extraDb->createCount() === 0, 'extra non-unique index tolerated, no CREATE');

// --- install() verification v2: native json reasons type accepted -----------
// (MySQL reports NULL charset/collation for json columns; the branch must
// accept before the charset comparison. MariaDB target uses longtext.)
$jsonDb = new PrequalFakeWpdb(true);
$jsonDefs = PrequalFakeWpdb::exactColumnDefinitions();
foreach ($jsonDefs as &$jdef) {
    if ($jdef['COLUMN_NAME'] === 'reasons') {
        $jdef['COLUMN_TYPE'] = 'json';
        $jdef['DATA_TYPE'] = 'json';
        $jdef['CHARACTER_SET_NAME'] = null;
        $jdef['COLLATION_NAME'] = null;
    }
}
unset($jdef);
$jsonDb->columnDefinitions = $jsonDefs;
$jsonThrew = false;
try {
    (new Store($jsonDb))->install();
} catch (RuntimeException) {
    $jsonThrew = true;
}
ck(!$jsonThrew && $jsonDb->createCount() === 0, 'native json reasons type accepted without CREATE');

// --- install() verification v2: SHOW COLUMNS failure is a metadata error ----
$colsDb = new PrequalFakeWpdb(true);
$colsDb->columnsMetadataFails = true;
$colsMessage = null;
try {
    (new Store($colsDb))->install();
} catch (RuntimeException $e) {
    $colsMessage = $e->getMessage();
}
ck($colsMessage === 'Prequalification schema metadata read failed.', 'SHOW COLUMNS failure (empty result + last_error) is the distinct metadata message');

// --- install() verification v2: json_valid spoofed via COMMENT rejected -----
$spoofDb = new PrequalFakeWpdb(true);
$spoofDb->createTableSql = "CREATE TABLE `wp_bakata_prequal_result_v1` (\n"
    . "  `reasons` longtext NOT NULL COMMENT 'json_valid(`reasons`)'\n"
    . ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci";
$spoofMessage = null;
try {
    (new Store($spoofDb))->install();
} catch (RuntimeException $e) {
    $spoofMessage = $e->getMessage();
}
ck($spoofMessage === 'Incompatible prequalification schema: reasons JSON definition mismatch.', 'json_valid only inside a column COMMENT does not satisfy the reasons check');

// --- install() verification v2: EXTRA / COLUMN_DEFAULT deviations ------------
$extraColDb = new PrequalFakeWpdb(true);
$extraDefs = PrequalFakeWpdb::exactColumnDefinitions();
foreach ($extraDefs as &$edef) {
    if ($edef['COLUMN_NAME'] === 'evaluated_at') {
        $edef['EXTRA'] = 'auto_increment';
    }
}
unset($edef);
$extraColDb->columnDefinitions = $extraDefs;
$extraColMessage = null;
try {
    (new Store($extraColDb))->install();
} catch (RuntimeException $e) {
    $extraColMessage = $e->getMessage();
}
ck($extraColMessage === 'Incompatible prequalification schema: column definition mismatch.', 'EXTRA auto_increment fails closed as column definition mismatch');

$defaultDb = new PrequalFakeWpdb(true);
$defaultDefs = PrequalFakeWpdb::exactColumnDefinitions();
foreach ($defaultDefs as &$ddef) {
    if ($ddef['COLUMN_NAME'] === 'status') {
        $ddef['COLUMN_DEFAULT'] = 'apto';
    }
}
unset($ddef);
$defaultDb->columnDefinitions = $defaultDefs;
$defaultMessage = null;
try {
    (new Store($defaultDb))->install();
} catch (RuntimeException $e) {
    $defaultMessage = $e->getMessage();
}
ck($defaultMessage === 'Incompatible prequalification schema: column definition mismatch.', 'unexpected COLUMN_DEFAULT fails closed as column definition mismatch');
echo "install PASS\n";

// --- prodUpsert() against the fake $wpdb (upsert seam omitted) --------------
function makeProdUpsertStore(PrequalFakeWpdb $db, PrequalFakeCatalog $catalog, PrequalFakeResults $results): Store
{
    // Identical seams to makeStore() except 'upsert' is omitted, so
    // runBatch() falls back to the production prodUpsert() on $db.
    return new Store($db, [
        'latestChunk' => static fn(?string $cursor, int $limit): array => $catalog->latestChunk($cursor, $limit),
        'loadExisting' => static function (array $identities) use ($results): array {
            $map = [];
            foreach ($identities as $identity) {
                if (isset($results->rows[$identity])) {
                    $map[$identity] = $results->rows[$identity];
                }
            }
            return $map;
        },
        'checkpointLoad' => static fn(): ?array => $results->checkpoint,
        'checkpointSave' => static function (array $checkpoint) use ($results): bool {
            $results->checkpoint = $checkpoint;
            ++$results->checkpointSaves;
            return true;
        },
        'duplicateCounts' => static function (array $chunkRows) use ($catalog): array {
            $pairCounts = [];
            foreach ($catalog->latestRows() as $row) {
                $payload = decodedPayload($row);
                $sku = trim((string) ($payload['sku'] ?? ''));
                if ($sku === '') {
                    continue;
                }
                $key = trim((string) ($payload['store'] ?? '')) . "\0" . $sku;
                $pairCounts[$key] = ($pairCounts[$key] ?? 0) + 1;
            }
            $map = [];
            foreach ($chunkRows as $row) {
                $payload = decodedPayload($row);
                $sku = trim((string) ($payload['sku'] ?? ''));
                $map[$row['identity']] = $sku === ''
                    ? 0
                    : ($pairCounts[trim((string) ($payload['store'] ?? '')) . "\0" . $sku] ?? 0);
            }
            return $map;
        },
        'resultRows' => static fn(): array => array_values($results->rows),
        'config' => Prequal::defaultConfig(),
        'now' => static fn(): int => $results->now,
    ]);
}

function prodUpsertSingleRowCatalog(string $label): PrequalFakeCatalog
{
    $catalog = new PrequalFakeCatalog();
    $catalog->add(catalogRow(
        basePayload(['external_id' => '500', 'sku' => 'SKU-' . $label]),
        obsAt(PREQUAL_T0 - 3600),
        identityFor('prod-upsert-' . $label)));
    return $catalog;
}

function prodUpsertFailure(PrequalFakeWpdb $db, PrequalFakeCatalog $catalog, PrequalFakeResults $results): ?string
{
    try {
        makeProdUpsertStore($db, $catalog, $results)->runAll();
    } catch (RuntimeException $e) {
        return $e->getMessage();
    }
    return null;
}

$upsertCatalog = new PrequalFakeCatalog();
$upsertIds = [];
for ($i = 0; $i < 250; ++$i) {
    $id = identityFor('prod-upsert-chunk-' . $i);
    $upsertIds[] = $id;
    $upsertCatalog->add(catalogRow(
        basePayload(['external_id' => (string) (1000 + $i), 'sku' => 'SKU-U' . $i]), $obs, $id));
}
$prodDb = new PrequalFakeWpdb(true);
$chunkRun = makeProdUpsertStore($prodDb, $upsertCatalog, new PrequalFakeResults())->runAll(250);
ck($chunkRun['scanned'] === 250 && $chunkRun['changed'] === 250 && $chunkRun['done'] === true, 'prod upsert run evaluates 250 rows');
$upsertStmts = $prodDb->upsertQueries();
ck(count($upsertStmts) === 3, '250-row prod upsert produces 3 INSERT statements');
$chunkSizes = [];
foreach ($upsertStmts as $stmt) {
    ck(str_contains($stmt, '=VALUES('), 'prod upsert uses VALUES() update syntax (MariaDB-compatible)');
    ck(!str_contains($stmt, 'baeval_new'), 'prod upsert uses no MySQL-only row alias');
    ck(str_contains($stmt, '`observed_at`=VALUES(`observed_at`)'), 'VALUES() form updates observed_at');
    ck(str_contains($stmt, '`record_payload`=VALUES(`record_payload`)'), 'VALUES() form updates record_payload');
    ck(!str_contains($stmt, '`identity`=VALUES('), 'VALUES() form leaves the identity PK out of the update list');
    $inStmt = 0;
    foreach ($upsertIds as $uid) {
        if (str_contains($stmt, "'" . $uid . "'")) {
            ++$inStmt;
        }
    }
    $chunkSizes[] = $inStmt;
}
ck($chunkSizes === [100, 100, 50], 'prod upsert chunks 250 rows as 100/100/50');
ck($prodDb->checkCurrentQueryInQuery === [true, true, true], 'prod upsert never lowers check_current_query during chunk INSERTs');
ck($prodDb->check_current_query === true && $prodDb->checkCurrentQuerySets === [], 'prod upsert assigns check_current_query zero times (wpdb __set ignores it)');
ck(!str_contains($storeSource, 'check_current_query') && !str_contains($storeSource, 'baeval_new'), 'store source contains no flag assignment and no row alias');
echo "prod upsert chunking + VALUES() shape PASS\n";

$failDb = new PrequalFakeWpdb(true);
$failDb->failOnQueryNumber = 1;
$failDb->forcedLastError = "1406 Data too long for column 'category' at row 1";
$failResults = new PrequalFakeResults();
ck(prodUpsertFailure($failDb, prodUpsertSingleRowCatalog('data-too-long'), $failResults)
    === "Prequalification result write failed: 1406 Data too long for column 'category' at row 1",
    'prod upsert surfaces the sanitized last_error');
ck($failResults->checkpointSaves === 0 && $failResults->checkpoint === null, 'failed prod upsert saves no checkpoint');
ck(count($failDb->upsertQueries()) === 1);
ck($failDb->checkCurrentQueryInQuery === [true], 'failed prod upsert ran with the initial check_current_query value');
ck($failDb->check_current_query === true && $failDb->checkCurrentQuerySets === [], 'failed prod upsert assigns check_current_query zero times');

$controlDb = new PrequalFakeWpdb(true);
$controlDb->failOnQueryNumber = 1;
$controlDb->forcedLastError = "1406\x00 Data\x1F too\x7Flong\ncategory\r\n";
$controlMsg = prodUpsertFailure($controlDb, prodUpsertSingleRowCatalog('control-chars'), new PrequalFakeResults());
ck($controlMsg === 'Prequalification result write failed: 1406 Data toolongcategory', 'control characters are stripped from last_error');
ck(is_string($controlMsg) && preg_match('/[\x00-\x1F\x7F]/', $controlMsg) !== 1, 'surfaced message carries no control characters');

$longDb = new PrequalFakeWpdb(true);
$longDb->failOnQueryNumber = 1;
$longDb->forcedLastError = str_repeat('á', 400);
ck(prodUpsertFailure($longDb, prodUpsertSingleRowCatalog('too-long'), new PrequalFakeResults())
    === 'Prequalification result write failed: ' . str_repeat('á', 300),
    '>300-char last_error is truncated at 300 characters (mb-safe)');

$emptyDb = new PrequalFakeWpdb(true);
$emptyDb->failOnQueryNumber = 1;
$emptyDb->forcedLastError = '';
ck(prodUpsertFailure($emptyDb, prodUpsertSingleRowCatalog('empty-error'), new PrequalFakeResults())
    === 'Prequalification result write failed: unknown', 'empty last_error surfaces as unknown');

$chunkFailDb = new PrequalFakeWpdb(true);
$chunkFailDb->failOnQueryNumber = 2;
$chunkFailDb->forcedLastError = '1205 Lock wait timeout exceeded; try restarting transaction';
$chunkFailResults = new PrequalFakeResults();
ck(prodUpsertFailure($chunkFailDb, $upsertCatalog, $chunkFailResults)
    === 'Prequalification result write failed: 1205 Lock wait timeout exceeded; try restarting transaction',
    'a failing chunk throws with that chunk last_error');
ck(count($chunkFailDb->upsertQueries()) === 2, 'chunk failure stops after the failing statement');
ck($chunkFailResults->checkpointSaves === 0 && $chunkFailResults->checkpoint === null, 'chunk failure saves no checkpoint');
echo "prod upsert failure surfacing PASS\n";

// --- prodUpsert never touches check_current_query ---------------------------
// Real wpdb::__set explicitly ignores writes to this property, so the
// #748 bypass was a no-op in WordPress. Production code must assign it
// zero times, whatever the prior value is.
$bypassDb = new PrequalFakeWpdb(true);
$bypassDb->check_current_query = false;
$bypassDb->resetCheckCurrentQuerySets(); // discard the test-side setup write
makeProdUpsertStore($bypassDb, prodUpsertSingleRowCatalog('prior-false'), new PrequalFakeResults())->runAll();
ck($bypassDb->checkCurrentQueryInQuery === [false], 'prior-false value is observed untouched during INSERT (no assignment)');
ck($bypassDb->check_current_query === false && $bypassDb->checkCurrentQuerySets === [], 'prod upsert leaves a prior-false check_current_query exactly as found');

$throwDb = new PrequalFakeWpdb(true);
$throwDb->throwOnQuery = true;
$throwResults = new PrequalFakeResults();
ck(prodUpsertFailure($throwDb, prodUpsertSingleRowCatalog('throw'), $throwResults)
    === 'Simulated query exception', 'query exception propagates from prod upsert');
ck($throwDb->checkCurrentQueryInQuery === [true], 'throwing query ran with the initial check_current_query value');
ck($throwDb->check_current_query === true && $throwDb->checkCurrentQuerySets === [], 'prod upsert assigns check_current_query zero times even when query() throws');
ck($throwResults->checkpointSaves === 0 && $throwResults->checkpoint === null, 'throwing prod upsert saves no checkpoint');

// Args-empty branch (all columns NULL -> no prepare args) via reflection.
$emptyArgsDb = new PrequalFakeWpdb(true);
$emptyRow = array_map(static fn(mixed $v): mixed => null, Store::rowFromRecord([]));
$prodUpsertMethod = new ReflectionMethod(Store::class, 'prodUpsert');
$prodUpsertMethod->invoke(new Store($emptyArgsDb), [$emptyRow]);
ck($emptyArgsDb->checkCurrentQueryInQuery === [true], 'args-empty prod upsert runs with the initial check_current_query value');
ck($emptyArgsDb->check_current_query === true && $emptyArgsDb->checkCurrentQuerySets === [], 'args-empty prod upsert assigns check_current_query zero times');
echo "prod upsert never touches check_current_query PASS\n";

echo "Commercial prequalification persistence PASS (" . $GLOBALS['ck_count'] . " assertions)\n";

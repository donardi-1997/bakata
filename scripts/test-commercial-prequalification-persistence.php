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
        'suggested_price' => 100000,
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

$schema = Store::schemaSql('wp_bakata_prequal_result_v1', 'DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci');
foreach ([
    'identity CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL',
    'observed_at CHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL',
    'digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL',
    'config_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL',
    'status VARCHAR(24) NOT NULL',
    'reasons JSON NOT NULL',
    'primary_reason VARCHAR(32) NULL',
    'category VARCHAR(512) NULL',
    'category_key CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL',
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
ck($results->rows[$idA]['observed_at'] === $obs && $results->rows[$idA]['rules_version'] === 'prequal-1.0.0');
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
ck($aggStore->countsByStatus('prequal-1.0.0') === ['apto' => 2, 'en_observacion' => 1, 'descartado_temporal' => 1]);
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
ck($sim['config_sha256'] === Prequal::configSha256($strictCfg) && $sim['rules_version'] === 'prequal-1.0.0');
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

echo "Commercial prequalification persistence PASS (" . $GLOBALS['ck_count'] . " assertions)\n";

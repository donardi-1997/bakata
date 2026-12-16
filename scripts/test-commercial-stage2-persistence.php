<?php
declare(strict_types=1);

// Standalone stage-2 persistence suite: no WordPress DB. In-memory
// fakes mirror the stage-1 persistence suite; seams receive the same
// row shapes the production $wpdb implementations produce/consume.
//
// Toy population (5 latest rows; A/B/D are stage-1 aptos under the
// default prequal config, C/E are not). Hand-checked BOS:
//   O1 PR(stock)      A70 B30 C10 D90 E50
//   O2 PR(spread)     A/C tie at 1/3 -> 60, B 25000/90000 -> 30,
//                     D 0.375 -> 90, E 10000/90000 -> 10
//   O3 PR_inv(crowd)  hogar x4 -> 40, camping x1 -> 90
//   O4                every title has 2 tokens with df=1, so every
//                     mean-idf is equal -> non-informative, excluded
//   O = mean(O1,O2,O3): A 56.67, B 33.33, D 90.00
//   C1 PR_inv(age)    ages [0,0,1,0,0] days -> 60 (C: 10)
//   C2                all 7 fields present -> 100 for every row
//   C3                A/B/C/E 3/3 -> 100; D 2/3 (camping seen once)
//   C4                no duplicate sku/title -> 100
//   C = mean(C1..C4): A 90.00, B 90.00, D 81.67
//   R2 PR_inv(wh cnt) norte x3 -> 30, sur x2 -> 80
//   R3 PR(price)      D50000->10, A/C60000 tie->40, B65000->70, E80000->90
//   R = mean(R2,R3): A 35.00, B 50.00, D 45.00
// Pareto (aptos only): hogar A(30000,.333,100) dominates
// B(25000,.278,50) -> A layer 1, B layer 2; camping D alone -> layer 1.
// Profitability for A (P=60000, declared unit 35000, platform fee
// bps(35000,250)=875+1000=1875, C_acq=36875; COD tariff
// 3000+bps(60000,300)=1800+2000=6800; CM0=825):
//   base (r2000,q500,cac5000,rec50%): CM=-4175, E=-10933
//   conservative (r3000,q1000,cac8000): CM=-7175, E=-17476
//   favorable (r1500,q200,cac3000,rec60%): CM=-2175, E=-6691

$GLOBALS['ck_count'] = 0;
$GLOBALS['__stage2_options'] = [];
$GLOBALS['__stage2_hooks'] = [];
if (!function_exists('get_option')) {
    function get_option(string $option, mixed $default = false): mixed
    {
        return $GLOBALS['__stage2_options'][$option] ?? $default;
    }
}
if (!function_exists('update_option')) {
    function update_option(string $option, mixed $value, mixed $autoload = null): bool
    {
        $GLOBALS['__stage2_options'][$option] = $value;
        return true;
    }
}
if (!function_exists('add_action')) {
    function add_action(string $hook, mixed $callback, int $priority = 10): void
    {
        $GLOBALS['__stage2_hooks'][] = [$hook, $callback, $priority];
    }
}
require __DIR__ . '/../wp-content/plugins/bakata-core/src/Intelligence/CommercialPrequalification.php';
require __DIR__ . '/../wp-content/plugins/bakata-core/src/Intelligence/CommercialPrequalificationStore.php';
require __DIR__ . '/../wp-content/plugins/bakata-core/src/Intelligence/CommercialProfitability.php';
require __DIR__ . '/../wp-content/plugins/bakata-core/src/Intelligence/OpportunityScore.php';
require __DIR__ . '/../wp-content/plugins/bakata-core/src/Intelligence/CommercialStage2Store.php';

use Bakata\Core\Intelligence\CommercialPrequalification as Prequal;
use Bakata\Core\Intelligence\CommercialPrequalificationStore as PrequalStore;
use Bakata\Core\Intelligence\CommercialProfitability as Profit;
use Bakata\Core\Intelligence\CommercialStage2Store as Store;

const STAGE2_T0 = 1796830000;

function ck(bool $ok, string $label = ''): void
{
    ++$GLOBALS['ck_count'];
    if (!$ok) {
        throw new RuntimeException('Assertion failed' . ($label !== '' ? ': ' . $label : ''));
    }
}

function ckFloat(mixed $actual, float $expected, string $label = ''): void
{
    ck(is_numeric($actual) && abs((float) $actual - $expected) < 1e-9, $label . ' (expected ' . $expected . ', got ' . var_export($actual, true) . ')');
}

function obsAt(int $ts): string
{
    return gmdate('Y-m-d\TH:i:s', $ts) . '.000Z';
}

function stage2IdentityFor(string $label): string
{
    return hash('sha256', 'stage2-persistence-' . $label);
}

function toyPayload(string $key): array
{
    $base = [
        'store' => 'Tienda uno',
        'supplier_store_id' => '1',
    ];
    return $base + match ($key) {
        'a' => ['external_id' => '101', 'sku' => 'S-A', 'title' => 'Alpha uno', 'display_price' => 60000, 'suggested_price' => 90000, 'display_stock' => 100, 'category' => 'Hogar', 'warehouse' => 'Bodega norte', 'observed_ts' => STAGE2_T0 - 3600],
        'b' => ['external_id' => '102', 'sku' => 'S-B', 'title' => 'Beta dos', 'display_price' => 65000, 'suggested_price' => 90000, 'display_stock' => 50, 'category' => 'Hogar', 'warehouse' => 'Bodega norte', 'observed_ts' => STAGE2_T0 - 7200],
        'c' => ['external_id' => '103', 'sku' => 'S-C', 'title' => 'Gamma tres', 'display_price' => 60000, 'suggested_price' => 90000, 'display_stock' => 10, 'category' => 'Hogar', 'warehouse' => 'Bodega sur', 'observed_ts' => STAGE2_T0 - 90000],
        'd' => ['external_id' => '104', 'sku' => 'S-D', 'title' => 'Delta cuatro', 'display_price' => 50000, 'suggested_price' => 80000, 'display_stock' => 200, 'category' => 'Camping', 'warehouse' => 'Bodega sur', 'observed_ts' => STAGE2_T0 - 3600],
        'e' => ['external_id' => '105', 'sku' => 'S-E', 'title' => 'Epsilon cinco', 'display_price' => 80000, 'suggested_price' => 90000, 'display_stock' => 80, 'category' => 'Hogar', 'warehouse' => 'Bodega norte', 'observed_ts' => STAGE2_T0 - 1800],
        'f' => ['external_id' => '106', 'sku' => 'S-F', 'title' => 'Zeta seis', 'display_price' => 70000, 'suggested_price' => 90000, 'display_stock' => 0, 'category' => 'Hogar', 'warehouse' => 'Bodega sur', 'observed_ts' => STAGE2_T0 - 3600],
        default => throw new InvalidArgumentException('unknown toy key ' . $key),
    };
}

function toyCatalogRow(string $key, string $identity): array
{
    $payload = toyPayload($key);
    $observedAt = obsAt((int) $payload['observed_ts']);
    unset($payload['observed_ts']);
    $encoded = (string) json_encode($payload, JSON_UNESCAPED_UNICODE);
    return [
        'identity' => $identity,
        'observed_at' => $observedAt,
        'digest' => hash('sha256', $encoded),
        'payload' => $encoded,
    ];
}

$idA = stage2IdentityFor('a');
$idB = stage2IdentityFor('b');
$idC = stage2IdentityFor('c');
$idD = stage2IdentityFor('d');
$idE = stage2IdentityFor('e');
$idF = stage2IdentityFor('f');

final class Stage2FakeCatalog
{
    /** @var list<array> every observation, latest selection applied on read */
    public array $observations = [];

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

final class Stage2FakePrequal
{
    /** @var array<string,array> identity => stage-1 DB row (rowFromRecord shape) */
    public array $rows = [];

    public function addFromCatalogRow(array $catalogRow): void
    {
        $normalized = Prequal::normalize($catalogRow);
        $record = Prequal::evaluate($normalized, Prequal::defaultConfig(), STAGE2_T0, ['sku_duplicate_count' => 0]);
        $this->rows[$catalogRow['identity']] = PrequalStore::rowFromRecord($record);
    }
}

final class Stage2FakeResults
{
    /** @var array<string,array> identity => stage-2 DB row */
    public array $rows = [];
    public ?array $checkpoint = null;
    public int $upsertCalls = 0;
    public int $checkpointSaves = 0;
    public int $now = STAGE2_T0;
}

/** @return array{0:Stage2FakeCatalog,1:Stage2FakePrequal} */
function makeToyWorld(): array
{
    global $idA, $idB, $idC, $idD, $idE;
    $catalog = new Stage2FakeCatalog();
    $prequal = new Stage2FakePrequal();
    foreach ([['a', $idA], ['b', $idB], ['c', $idC], ['d', $idD], ['e', $idE]] as [$key, $id]) {
        $row = toyCatalogRow($key, $id);
        $catalog->add($row);
        $prequal->addFromCatalogRow($row);
    }
    return [$catalog, $prequal];
}

function fullProfitConfig(array $unitCosts = []): array
{
    return [
        'schema' => Profit::SCHEMA,
        'config_version' => 'profitability-1.0.0',
        'acquisition' => [
            'mode' => 'sale_price_payable',
            'platform_fee_pct_bps' => 250,
            'platform_fee_fixed_cop' => 1000,
        ],
        'acquisition_unit_costs_cop' => $unitCosts,
        'logistics' => [
            'default' => [
                'outbound_cop' => 12000,
                'return_freight_cop' => 10000,
                'cod_fixed_cop' => 3000,
                'cod_pct_bps' => 300,
                'insurance_cop' => 2000,
            ],
            'by_warehouse' => [],
        ],
        'handling' => ['packaging_cop' => 2000, 'handling_cop' => 1500],
        'scenarios' => [
            'conservative' => ['refusal_bps' => 3000, 'return_bps' => 1000, 'cac_cop_per_dispatched' => 8000, 'recovery_pct_bps' => 5000],
            'base' => ['refusal_bps' => 2000, 'return_bps' => 500, 'cac_cop_per_dispatched' => 5000, 'recovery_pct_bps' => 5000],
            'favorable' => ['refusal_bps' => 1500, 'return_bps' => 200, 'cac_cop_per_dispatched' => 3000, 'recovery_pct_bps' => 6000],
        ],
        'prepaid_mix_bps' => 0,
        'gateway' => null,
        'provisional' => false,
    ];
}

function declaredStage2Config(array $unitCosts, ?int $floorConfidence = null, ?int $ceilingRisk = null): array
{
    return [
        'schema' => 'bakata-stage2-config-v1',
        'profitability' => fullProfitConfig($unitCosts),
        'bos' => [
            'version' => 'bos-1.0.0',
            'floor_confidence' => $floorConfidence,
            'ceiling_risk' => $ceilingRisk,
        ],
    ];
}

function makeStore(
    Stage2FakeCatalog $catalog,
    Stage2FakePrequal $prequal,
    Stage2FakeResults $results,
    ?array $stage2Config = null,
    bool $omitConfigSeam = false,
    ?Closure $upsertOverride = null,
): Store {
    $seams = [
        'latestChunk' => static fn(?string $cursor, int $limit): array => $catalog->latestChunk($cursor, $limit),
        'aptoRows' => static function (string $rulesVersion) use ($prequal): array {
            $out = [];
            foreach ($prequal->rows as $row) {
                if ($row['status'] === 'apto' && $row['rules_version'] === $rulesVersion) {
                    $out[] = $row;
                }
            }
            return $out;
        },
        'loadExisting' => static function (array $identities) use ($results): array {
            $map = [];
            foreach ($identities as $identity) {
                if (isset($results->rows[$identity])) {
                    $map[$identity] = $results->rows[$identity];
                }
            }
            return $map;
        },
        'upsert' => $upsertOverride ?? static function (array $rows) use ($results): void {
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
        'resultRows' => static fn(): array => array_values($results->rows),
        'prequalConfig' => Prequal::defaultConfig(),
        'now' => static fn(): int => $results->now,
    ];
    if (!$omitConfigSeam) {
        $seams['config'] = $stage2Config ?? Store::defaultConfig();
    }
    return new Store(null, $seams);
}

function recordOf(array $dbRow): array
{
    $record = json_decode((string) $dbRow['record_payload'], true, 12);
    ck(is_array($record), 'record_payload decodes');
    return $record;
}

function expectedPopulationSha(Stage2FakeCatalog $catalog): string
{
    $lines = [];
    foreach ($catalog->latestRows() as $row) {
        $lines[] = $row['identity'] . '|' . $row['observed_at'] . '|' . $row['digest'];
    }
    sort($lines, SORT_STRING);
    return hash('sha256', implode("\n", $lines));
}

function queueIdentities(array $rows): array
{
    return array_map(static fn(array $row): string => (string) $row['identity'], $rows);
}

// --- registration + pure schema SQL + config validation ---------------------
Store::register();
ck($GLOBALS['__stage2_hooks'] === [
    ['wp_ajax_bakata_stage2_batch', [Store::class, 'ajaxBatch'], 10],
    ['admin_post_bakata_stage2_save_config', [Store::class, 'saveConfigAdminPost'], 10],
], 'register() wires ajax + admin-post hooks only');
ck(Store::TABLE_SUFFIX === 'bakata_stage2_result_v1' && Store::CHECKPOINT_OPTION === 'bakata_stage2_checkpoint_v1');
ck(Store::CONFIG_OPTION === 'bakata_stage2_config_v1' && Store::OPTION === 'bakata_stage2_config_v1');
ck(Store::AJAX_ACTION === 'bakata_stage2_batch' && Store::ADMIN_POST_ACTION === 'bakata_stage2_save_config');
ck(Store::BOS_VERSION === 'bos-1.0.0');

$runnerSource = (string) file_get_contents(__DIR__ . '/run-bakata-stage2-eval.php');
ck(str_contains($runnerSource, "CommercialStage2Store(\$GLOBALS['wpdb'])"), 'runner passes $GLOBALS[wpdb] to the store');
ck(str_contains($runnerSource, "preg_replace('/[\\x00-\\x1F\\x7F]/', '', \$e->getMessage())") && str_contains($runnerSource, 'substr($message, 0, 300)'), 'runner catch prints sanitized, truncated exception message');
$storeSource = (string) file_get_contents(__DIR__ . '/../wp-content/plugins/bakata-core/src/Intelligence/CommercialStage2Store.php');
ck(str_contains($storeSource, "'Commercial stage-2 evaluation failed: ' . get_class(\$e) . ': ' . \$message"), 'WP-CLI catch prints exception class and sanitized message');
ck(str_contains($storeSource, "preg_replace('/[\\x00-\\x1F\\x7F]/', '', \$e->getMessage())") && str_contains($storeSource, 'substr($message, 0, 300)'), 'WP-CLI catch sanitizes and truncates the exception message');
ck(!str_contains($storeSource, 'check_current_query'), 'store source never assigns the wpdb current-query flag');
ck(!str_contains($storeSource, 'baeval_new'), 'store source contains no MySQL-only row alias');

$schema = Store::schemaSql('wp_bakata_stage2_result_v1', 'DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci');
foreach ([
    'identity CHAR(64) COLLATE utf8mb4_bin NOT NULL',
    'prequal_evaluation_id CHAR(64) COLLATE utf8mb4_bin NOT NULL',
    'prequal_config_sha256 CHAR(64) COLLATE utf8mb4_bin NOT NULL',
    'population_sha256 CHAR(64) COLLATE utf8mb4_bin NOT NULL',
    'stage2_config_sha256 CHAR(64) COLLATE utf8mb4_bin NOT NULL',
    'bos_version VARCHAR(32) NOT NULL',
    'stage1_status VARCHAR(24) NOT NULL',
    'opportunity DECIMAL(5,2) NULL',
    'confidence DECIMAL(5,2) NULL',
    'risk DECIMAL(5,2) NULL',
    'pareto_layer INT NULL',
    'pareto_stratum VARCHAR(512) NULL',
    'pareto_track VARCHAR(16) NULL',
    'gates JSON NOT NULL',
    'profitability JSON NOT NULL',
    'evaluated_at BIGINT UNSIGNED NOT NULL',
    'record_payload LONGTEXT NOT NULL',
    'PRIMARY KEY (identity)',
    'KEY stage2_layer_opportunity (pareto_layer, opportunity)',
    'KEY stage2_confidence (confidence)',
    'KEY stage2_risk (risk)',
    ') ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci',
] as $needle) {
    ck(str_contains($schema, $needle), 'schema contains: ' . $needle);
}
ck(!str_contains($schema, 'CHARACTER SET ascii'), 'schemaSql contains no legacy charset (pure table-default charset)');
ck(substr_count($schema, 'COLLATE utf8mb4_bin') === 5, 'schemaSql hash columns carry COLLATE utf8mb4_bin');
ck(substr_count($schema, 'CHARACTER SET') === 1, 'schemaSql pins CHARACTER SET only in the table-default suffix (no per-column CHARACTER SET)');
ck(Store::schemaSql('wp_bakata_stage2_result_v1') === $schema, 'schemaSql() without collate pins the same utf8mb4 suffix');
ck(Store::schemaSql('wp_bakata_stage2_result_v1', 'DEFAULT CHARACTER SET ascii COLLATE ascii_general_ci') === $schema, 'schemaSql ignores a legacy $charsetCollate argument');
ck(Store::schemaSql('wp_bakata_stage2_result_v1', 'nonsense value') === $schema, 'schemaSql ignores any $charsetCollate argument');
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

$defaultCfg = Store::defaultConfig();
ck($defaultCfg['schema'] === 'bakata-stage2-config-v1');
ck($defaultCfg['profitability'] === Profit::defaultConfig(), 'default profitability is the engine skeleton (no invented rates)');
ck($defaultCfg['bos'] === ['version' => 'bos-1.0.0', 'floor_confidence' => null, 'ceiling_risk' => null]);
ck(Store::validateConfig($defaultCfg) === $defaultCfg, 'default config validates to itself');
ck(preg_match('/\A[a-f0-9]{64}\z/D', Store::configSha256($defaultCfg)) === 1);
$declaredBase = declaredStage2Config([$idA => 35000]);
ck(Store::validateConfig($declaredBase) === $declaredBase, 'declared test config validates to itself');
$shuffled = ['bos' => $declaredBase['bos'], 'profitability' => $declaredBase['profitability'], 'schema' => $declaredBase['schema']];
ck(Store::validateConfig($shuffled) === $declaredBase, 'validateConfig canonicalizes key order');
ck(Store::configSha256($shuffled) === Store::configSha256($declaredBase), 'configSha256 is key-order independent');

$invalidConfigs = [];
$b = $declaredBase; $b['extra'] = 1; $invalidConfigs[] = $b;
$b = $declaredBase; unset($b['bos']); $invalidConfigs[] = $b;
$b = $declaredBase; $b['schema'] = 'other'; $invalidConfigs[] = $b;
$b = $declaredBase; $b['bos']['extra'] = 1; $invalidConfigs[] = $b;
$b = $declaredBase; $b['bos']['version'] = 'bos-2.0.0'; $invalidConfigs[] = $b;
$b = $declaredBase; $b['bos']['floor_confidence'] = 101; $invalidConfigs[] = $b;
$b = $declaredBase; $b['bos']['floor_confidence'] = -1; $invalidConfigs[] = $b;
$b = $declaredBase; $b['bos']['floor_confidence'] = 50.0; $invalidConfigs[] = $b;
$b = $declaredBase; $b['bos']['ceiling_risk'] = '50'; $invalidConfigs[] = $b;
$b = $declaredBase; $b['bos']['ceiling_risk'] = true; $invalidConfigs[] = $b;
$b = $declaredBase; $b['profitability']['acquisition']['mode'] = 'guess'; $invalidConfigs[] = $b;
$b = $declaredBase; unset($b['profitability']['scenarios']['base']); $invalidConfigs[] = $b;
$b = $declaredBase; $b['profitability']['handling']['packaging_cop'] = '2000'; $invalidConfigs[] = $b;
foreach ($invalidConfigs as $invalid) {
    ck(Store::validateConfig($invalid) === null, 'invalid stage-2 config rejected');
}
ck(Store::validateConfig(null) === null && Store::validateConfig('x') === null);
echo "schema + registration + config validation PASS\n";

// --- first run: aptos only, hand-checked BOS/Pareto/profitability ----------
[$catalog, $prequal] = makeToyWorld();
ck($prequal->rows[$idA]['status'] === 'apto' && $prequal->rows[$idB]['status'] === 'apto' && $prequal->rows[$idD]['status'] === 'apto', 'toy A/B/D are stage-1 aptos');
ck($prequal->rows[$idC]['status'] !== 'apto' && $prequal->rows[$idE]['status'] !== 'apto', 'toy C/E are not stage-1 aptos');

$results = new Stage2FakeResults();
$units = [$idA => 35000, $idB => 40000, $idD => 30000];
$declaredCfg = declaredStage2Config($units);
$store = makeStore($catalog, $prequal, $results, $declaredCfg);
$popSha = expectedPopulationSha($catalog);
$stage2Sha = Store::configSha256($declaredCfg);
$sortedAptos = [$idA, $idB, $idD];
sort($sortedAptos, SORT_STRING);

$run = $store->runAll();
ck($run === [
    'scanned' => 3, 'changed' => 3, 'skipped' => 0, 'anomalies' => 0, 'done' => true,
    'evaluated_at' => STAGE2_T0, 'population' => 5, 'population_sha256' => $popSha,
    'stage2_config_sha256' => $stage2Sha, 'bos_version' => 'bos-1.0.0',
    'counts_by_gate' => ['G1_fail' => 0, 'G2_fail' => 0, 'not_configured' => 3],
    'counts_by_layer' => [1 => 2, 2 => 1],
], 'first runAll evaluates the 3 aptos only (non-aptos excluded)');
$storedIds = array_keys($results->rows);
sort($storedIds, SORT_STRING);
ck($storedIds === $sortedAptos, 'only apto identities are stored');
ck(!isset($results->rows[$idC]) && !isset($results->rows[$idE]), 'non-apto rows are never written');

// Hand-checked BOS expectations: [O, C, R] per apto.
$expectedBos = [
    $idA => [56.67, 90.0, 35.0],
    $idB => [33.33, 90.0, 50.0],
    $idD => [90.0, 81.67, 45.0],
];
$expectedLayer = [$idA => 1, $idB => 2, $idD => 1];
$expectedStratum = [$idA => 'hogar', $idB => 'hogar', $idD => 'camping'];
foreach ($expectedBos as $identity => [$expO, $expC, $expR]) {
    $row = $results->rows[$identity];
    $record = recordOf($row);
    ckFloat($record['indexes']['O'], $expO, 'hand-checked O for ' . $identity);
    ckFloat($record['indexes']['C'], $expC, 'hand-checked C for ' . $identity);
    ckFloat($record['indexes']['R'], $expR, 'hand-checked R for ' . $identity);
    ck($row['pareto_layer'] === $expectedLayer[$identity], 'hand-checked pareto layer');
    ck($row['pareto_stratum'] === $expectedStratum[$identity], 'hand-checked pareto stratum');
    ck($row['pareto_track'] === 'stock_known');
    ck($row['stage1_status'] === 'apto' && $row['bos_version'] === 'bos-1.0.0');
    ck($row['population_sha256'] === $popSha && $row['stage2_config_sha256'] === $stage2Sha);
    $prequalRecord = json_decode((string) $prequal->rows[$identity]['record_payload'], true, 12);
    ck($row['prequal_evaluation_id'] === $prequalRecord['evaluation_id'], 'prequal_evaluation_id snapshots the stage-1 record');
    ck($row['prequal_config_sha256'] === Prequal::configSha256(Prequal::defaultConfig()));
    ck($record['prequal_rules_version'] === 'prequal-1.1.0');
    ck($record['gates'] === ['G0' => true, 'G1' => 'not_configured', 'G2' => 'not_configured'], 'null floors => gates not_configured');
    ck($record['commercial_authorized'] === false);
    ck($record['bos_manifest']['population'] === 5 && $record['bos_manifest']['version'] === 'bos-1.0.0');
    ck($record['bos']['components']['O4']['included'] === false && $record['bos']['components']['O4']['reason'] === 'non_informative', 'equal mean-idf excludes O4');
}
ck($results->rows[$idA]['opportunity'] === '56.67' && $results->rows[$idA]['confidence'] === '90.00' && $results->rows[$idA]['risk'] === '35.00', 'DECIMAL formatting to 2dp');
ck($results->rows[$idD]['confidence'] === '81.67');

// Hand-checked profitability for A (see header arithmetic).
$recordA = recordOf($results->rows[$idA]);
ck($recordA['profitability']['base']['status'] === 'computed');
ck($recordA['profitability']['base']['components']['acquisition_unit_cop'] === 35000);
ck($recordA['profitability']['base']['components']['platform_fee_cop'] === 1875);
ck($recordA['profitability']['base']['components']['acquisition_cop'] === 36875);
ck($recordA['profitability']['base']['components']['cod_fee_cop'] === 6800);
ck($recordA['profitability']['base']['components']['CM_kept_cop'] === -4175, 'hand-checked CM_kept base');
ck($recordA['profitability']['base']['E_CM_ship_cop'] === -10933, 'hand-checked E base');
ck($recordA['profitability']['conservative']['components']['CM_kept_cop'] === -7175);
ck($recordA['profitability']['conservative']['E_CM_ship_cop'] === -17476, 'hand-checked E conservative');
ck($recordA['profitability']['favorable']['components']['CM_kept_cop'] === -2175);
ck($recordA['profitability']['favorable']['E_CM_ship_cop'] === -6691, 'hand-checked E favorable');
foreach ([$idB, $idD] as $identity) {
    $rec = recordOf($results->rows[$identity]);
    foreach (['conservative', 'base', 'favorable'] as $scenario) {
        ck($rec['profitability'][$scenario]['status'] === 'computed', 'declared unit costs compute every scenario');
    }
}
ck(recordOf($results->rows[$idB])['profitability']['base']['components']['acquisition_cop'] === 42000, 'B acquisition: 40000 + bps(40000,250)=1000 + 1000');
ck(recordOf($results->rows[$idD])['profitability']['base']['components']['cod_fee_cop'] === 6500, 'D COD: 3000 + bps(50000,300)=1500 + 2000');
ck($results->checkpoint === [
    'done' => true,
    'cursor_identity' => $sortedAptos[2],
    'population_sha256' => $popSha,
    'config_sha256' => $stage2Sha,
    'evaluated_at' => STAGE2_T0,
], 'checkpoint records completion after the full pass');
echo "first run PASS\n";

// --- aggregates / listQueue / getResult --------------------------------------
ck($store->countsByLayer() === [1 => 2, 2 => 1]);
ck($store->summarize() === [
    'total_aptos_evaluated' => 3,
    'layers' => [1 => 2, 2 => 1],
    'gates' => ['G1_fail' => 0, 'G2_fail' => 0, 'not_configured' => 3],
    'index_availability' => ['O' => 3, 'C' => 3, 'R' => 3],
    'profitability_availability' => ['computed' => 3, 'insufficient_cost_data' => 0],
], 'summarize() shape and counts');
ck(queueIdentities($store->listQueue()) === [$idD, $idA, $idB], 'queue order: layer asc, O desc (D90 before A56.67), then layer 2');
ck(queueIdentities($store->listQueue(1)) === [$idD, $idA]);
ck(queueIdentities($store->listQueue(2)) === [$idB]);
ck(queueIdentities($store->listQueue(null, hash('sha256', 'hogar'))) === [$idA, $idB], 'categoryKey filter (stage-1 category_key derivation)');
ck(queueIdentities($store->listQueue(null, hash('sha256', 'camping'))) === [$idD]);
ck(queueIdentities($store->listQueue(null, null, '1')) === [$idD, $idA, $idB], 'providerKey filter');
ck($store->listQueue(null, null, '999') === [], 'unknown providerKey matches nothing');
$page1 = $store->listQueue(null, null, null, null, 2);
ck(queueIdentities($page1) === [$idD, $idA], 'queue page 1');
$page2 = $store->listQueue(null, null, null, Store::queueCursorForRow($page1[1]), 2);
ck(queueIdentities($page2) === [$idB], 'opaque tuple cursor continues the queue');
ck(queueIdentities($store->listQueue(null, null, null, $idA, 2)) === [$idB], 'plain identity cursor also continues the queue');
$badCursor = false;
try {
    $store->listQueue(null, null, null, 'not-a-cursor');
} catch (InvalidArgumentException) {
    $badCursor = true;
}
ck($badCursor, 'malformed cursor is rejected');
$badLayer = false;
try {
    $store->listQueue(0);
} catch (InvalidArgumentException) {
    $badLayer = true;
}
ck($badLayer, 'layer below 1 is rejected');
$fullA = $store->getResult($idA);
ck(is_array($fullA) && $fullA['identity'] === $idA, 'getResult returns the full record');
ckFloat($fullA['indexes']['O'], 56.67, 'getResult O hand-checked');
ck($fullA['profitability']['base']['E_CM_ship_cop'] === -10933 && $fullA['pareto_layer'] === 1 && $fullA['pareto_stratum'] === 'hogar');
ck($store->getResult(hash('sha256', 'stage2-persistence-unknown')) === null);
$badIdentity = false;
try {
    $store->getResult('bogus');
} catch (InvalidArgumentException) {
    $badIdentity = true;
}
ck($badIdentity, 'getResult rejects a malformed identity');
echo "aggregates PASS\n";

// --- idempotent replay ---------------------------------------------------------
$snapshot = $results->rows;
$upsertsBefore = $results->upsertCalls;
$run2 = $store->runAll();
ck($run2['scanned'] === 3 && $run2['changed'] === 0 && $run2['skipped'] === 3 && $run2['anomalies'] === 0 && $run2['done'] === true, 'second identical run is a no-op');
ck($results->rows === $snapshot, 'idempotent replay leaves every row byte-identical');
ck($results->upsertCalls === $upsertsBefore, 'idempotent replay performs no upserts');
echo "idempotence PASS\n";

// --- simulation writes nothing ---------------------------------------------------
$snapshot = $results->rows;
$checkpointSnapshot = $results->checkpoint;
$upsertsBefore = $results->upsertCalls;
$savesBefore = $results->checkpointSaves;
$floorsCfg = declaredStage2Config($units, 85, 45);
$sim = $store->simulateCandidate($floorsCfg, STAGE2_T0);
ck($sim === [
    'valid' => true,
    'stage2_config_sha256' => Store::configSha256($floorsCfg),
    'bos_version' => 'bos-1.0.0',
    'population' => 5,
    'population_sha256' => $popSha,
    'apto_count' => 3,
    'anomalies' => 0,
    'counts_by_gate' => ['G1_fail' => 1, 'G2_fail' => 1, 'not_configured' => 0],
    'counts_by_layer' => [1 => 2, 2 => 1],
    'queue_identities' => [$idD, $idA, $idB],
    'index_availability' => ['O' => 3, 'C' => 3, 'R' => 3],
    'profitability_availability' => ['computed' => 3, 'insufficient_cost_data' => 0],
    'evaluated_at' => STAGE2_T0,
], 'simulateCandidate gates: A pass/pass, B G2 fail (R50>45), D G1 fail (C81.67<85)');
ck($results->rows === $snapshot && $results->checkpoint === $checkpointSnapshot, 'simulateCandidate writes no rows and no checkpoint');
ck($results->upsertCalls === $upsertsBefore && $results->checkpointSaves === $savesBefore);
$simInvalid = $store->simulateCandidate(['bogus' => 1], STAGE2_T0);
ck($simInvalid['valid'] === false && $simInvalid['stage2_config_sha256'] === null && $simInvalid['queue_identities'] === [] && $simInvalid['apto_count'] === 0, 'invalid candidate fails closed');
ck($results->rows === $snapshot && $results->checkpoint === $checkpointSnapshot, 'invalid simulation also writes nothing');
echo "simulate PASS\n";

// --- crash mid-run: checkpoint untouched, rerun idempotent redo ------------------
[$crashCatalog, $crashPrequal] = makeToyWorld();
$crashResults = new Stage2FakeResults();
$crashCalls = 0;
$crashingUpsert = static function (array $rows) use ($crashResults, &$crashCalls): void {
    ++$crashCalls;
    if ($crashCalls === 2) {
        throw new RuntimeException('Simulated upsert crash');
    }
    foreach ($rows as $row) {
        $crashResults->rows[$row['identity']] = $row;
    }
};
$crashed = false;
try {
    makeStore($crashCatalog, $crashPrequal, $crashResults, $declaredCfg, false, $crashingUpsert)->runAll(2);
} catch (RuntimeException $e) {
    $crashed = $e->getMessage() === 'Simulated upsert crash';
}
ck($crashed, 'mid-run upsert crash propagates');
ck(count($crashResults->rows) === 2 && $crashResults->checkpoint === null && $crashResults->checkpointSaves === 0, 'crash leaves the checkpoint untouched');
$redo = makeStore($crashCatalog, $crashPrequal, $crashResults, $declaredCfg)->runAll(2);
ck($redo['scanned'] === 3 && $redo['changed'] === 1 && $redo['skipped'] === 2 && $redo['done'] === true, 'rerun redoes idempotently: written chunk skips');
ck(count($crashResults->rows) === 3 && $crashResults->checkpoint !== null && $crashResults->checkpoint['done'] === true);
echo "crash/checkpoint PASS\n";

// --- skeleton config (loadConfig fallback): honest insufficient data ------------
[$skelCatalog, $skelPrequal] = makeToyWorld();
$skelResults = new Stage2FakeResults();
$GLOBALS['__stage2_options'] = [];
$skelStore = makeStore($skelCatalog, $skelPrequal, $skelResults, null, true);
$skelRun = $skelStore->runAll();
ck($skelRun['scanned'] === 3 && $skelRun['changed'] === 3 && $skelRun['counts_by_gate'] === ['G1_fail' => 0, 'G2_fail' => 0, 'not_configured' => 3]);
$skelRecordA = recordOf($skelResults->rows[$idA]);
ckFloat($skelRecordA['indexes']['O'], 56.67, 'BOS is unaffected by the profitability skeleton');
foreach (['conservative', 'base', 'favorable'] as $scenario) {
    $out = $skelRecordA['profitability'][$scenario];
    ck($out['status'] === 'insufficient_cost_data', 'skeleton scenario computes nothing');
    ck($out['E_CM_ship_cop'] === null && $out['CAC_max_cop'] === null && $out['r_star_bps'] === null, 'no invented contribution outputs');
    ck($out['components']['acquisition_cop'] === null && $out['components']['CM_kept_cop'] === null, 'no invented cost components');
    ck(in_array('acquisition_cost_unknown', $out['missing_codes'], true), 'engine missing codes surface honestly');
}
ck($skelStore->summarize()['profitability_availability'] === ['computed' => 0, 'insufficient_cost_data' => 3]);
ck(!array_key_exists(Store::CONFIG_OPTION, $GLOBALS['__stage2_options']), 'loadConfig fallback never persists the default config');
echo "skeleton fallback PASS\n";

// --- population change re-evaluates; config change re-evaluates ------------------
$fCatalogRow = toyCatalogRow('f', $idF);
$catalog->add($fCatalogRow);
$prequal->addFromCatalogRow($fCatalogRow);
ck($prequal->rows[$idF]['status'] !== 'apto', 'F is a non-apto population addition');
$results->now = STAGE2_T0 + 600;
$popRun = $store->runAll();
ck($popRun['scanned'] === 3 && $popRun['changed'] === 3 && $popRun['skipped'] === 0 && $popRun['population'] === 6, 'population change re-evaluates every apto');
ck($popRun['population_sha256'] !== $popSha, 'population_sha256 tracks the population');
ck(!isset($results->rows[$idF]), 'population-only non-apto is never stored');
foreach ($results->rows as $row) {
    ck($row['population_sha256'] === $popRun['population_sha256']);
}
$results->now = STAGE2_T0 + 1200;
$floorsStore = makeStore($catalog, $prequal, $results, $floorsCfg);
$cfgRun = $floorsStore->runAll();
ck($cfgRun['scanned'] === 3 && $cfgRun['changed'] === 3 && $cfgRun['skipped'] === 0, 'stage-2 config change re-evaluates every apto');
ck($cfgRun['counts_by_gate'] === ['G1_fail' => 1, 'G2_fail' => 1, 'not_configured' => 0]);
ck(recordOf($results->rows[$idA])['gates'] === ['G0' => true, 'G1' => 'pass', 'G2' => 'pass']);
ck(recordOf($results->rows[$idB])['gates'] === ['G0' => true, 'G1' => 'pass', 'G2' => 'fail']);
ck(recordOf($results->rows[$idD])['gates'] === ['G0' => true, 'G1' => 'fail', 'G2' => 'pass']);
ck($floorsStore->summarize()['gates'] === ['G1_fail' => 1, 'G2_fail' => 1, 'not_configured' => 0]);
echo "population/config change PASS\n";

// --- saveConfig / loadConfig against stubbed options ------------------------------
$GLOBALS['__stage2_options'] = [];
$plain = new Store(null);
ck(Store::loadConfig() === null, 'missing option loads as null (fail-closed)');
$customSave = declaredStage2Config([$idA => 40000], 10, 90);
ck($plain->saveConfig($customSave) === true, 'valid config saves');
ck($GLOBALS['__stage2_options'][Store::CONFIG_OPTION] === json_encode(Store::validateConfig($customSave), JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES), 'saved JSON is the canonical validated config');
ck(Store::loadConfig() === Store::validateConfig($customSave), 'saved config loads back validated');
$storedBefore = $GLOBALS['__stage2_options'][Store::CONFIG_OPTION];
ck($plain->saveConfig(['bogus' => 1]) === false, 'invalid config is rejected');
ck($GLOBALS['__stage2_options'][Store::CONFIG_OPTION] === $storedBefore, 'invalid save leaves the option unchanged');
$badFloor = $customSave;
$badFloor['bos']['floor_confidence'] = 101;
ck($plain->saveConfig($badFloor) === false && $GLOBALS['__stage2_options'][Store::CONFIG_OPTION] === $storedBefore, 'out-of-range floor is rejected untouched');
$badType = $customSave;
$badType['bos']['ceiling_risk'] = '90';
ck($plain->saveConfig($badType) === false && $GLOBALS['__stage2_options'][Store::CONFIG_OPTION] === $storedBefore, 'string floor is rejected untouched');
$GLOBALS['__stage2_options'][Store::CONFIG_OPTION] = 'not-json{';
ck(Store::loadConfig() === null, 'corrupt option loads as null');
$GLOBALS['__stage2_options'] = [];
ck($plain->saveConfig(['bogus' => 1]) === false && !array_key_exists(Store::CONFIG_OPTION, $GLOBALS['__stage2_options']), 'invalid save with no prior option writes nothing');
echo "saveConfig PASS\n";

// --- install() against a fake $wpdb (CREATE only when absent) ---------------------
if (!defined('ARRAY_A')) {
    define('ARRAY_A', 'ARRAY_A');
}
if (!function_exists('current_user_can')) {
    function current_user_can(string $capability): bool
    {
        return $capability === 'manage_options';
    }
}

final class Stage2FakeWpdb
{
    public string $prefix = 'wp_';
    public string $last_error = '';
    // check_current_query is intentionally NOT a declared property:
    // accesses route through __get/__set and record assignments, so
    // assertions prove production code never assigns it at all.
    private bool $checkCurrentQueryValue = true;
    /** @var list<mixed> every value assigned to the flag via __set. */
    public array $checkCurrentQuerySets = [];
    /** @var list<bool> flag observed at each query() call. */
    public array $checkCurrentQueryInQuery = [];
    /** When true, query() throws instead of returning. */
    public bool $throwOnQuery = false;
    /** When > 0, the Nth query() call (1-based) fails with $forcedLastError. */
    public int $failOnQueryNumber = 0;
    public string $forcedLastError = '';
    /** @var list<string> SQL passed to query(). */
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
            'identity', 'prequal_evaluation_id', 'prequal_config_sha256',
            'population_sha256', 'stage2_config_sha256', 'bos_version',
            'stage1_status', 'opportunity', 'confidence', 'risk', 'pareto_layer',
            'pareto_stratum', 'pareto_track', 'gates', 'profitability',
            'evaluated_at', 'record_payload',
        ];
    }

    /** @return list<array{Key_name:string,Seq_in_index:int,Column_name:string,Non_unique:int,Sub_part:?int}> */
    public static function exactIndexRows(): array
    {
        $rows = [];
        foreach ([
            'PRIMARY' => ['identity'],
            'stage2_layer_opportunity' => ['pareto_layer', 'opportunity'],
            'stage2_confidence' => ['confidence'],
            'stage2_risk' => ['risk'],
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
     * the MariaDB representation (gates/profitability = longtext +
     * json_valid CHECKs).
     *
     * @return list<array{COLUMN_NAME:string,ORDINAL_POSITION:int,COLUMN_TYPE:string,DATA_TYPE:string,IS_NULLABLE:string,CHARACTER_SET_NAME:?string,COLLATION_NAME:?string}>
     */
    public static function exactColumnDefinitions(): array
    {
        $defs = [
            ['identity', 'char(64)', 'char', 'NO', 'utf8mb4', 'utf8mb4_bin'],
            ['prequal_evaluation_id', 'char(64)', 'char', 'NO', 'utf8mb4', 'utf8mb4_bin'],
            ['prequal_config_sha256', 'char(64)', 'char', 'NO', 'utf8mb4', 'utf8mb4_bin'],
            ['population_sha256', 'char(64)', 'char', 'NO', 'utf8mb4', 'utf8mb4_bin'],
            ['stage2_config_sha256', 'char(64)', 'char', 'NO', 'utf8mb4', 'utf8mb4_bin'],
            ['bos_version', 'varchar(32)', 'varchar', 'NO', 'utf8mb4', 'utf8mb4_unicode_ci'],
            ['stage1_status', 'varchar(24)', 'varchar', 'NO', 'utf8mb4', 'utf8mb4_unicode_ci'],
            ['opportunity', 'decimal(5,2)', 'decimal', 'YES', null, null],
            ['confidence', 'decimal(5,2)', 'decimal', 'YES', null, null],
            ['risk', 'decimal(5,2)', 'decimal', 'YES', null, null],
            ['pareto_layer', 'int(11)', 'int', 'YES', null, null],
            ['pareto_stratum', 'varchar(512)', 'varchar', 'YES', 'utf8mb4', 'utf8mb4_unicode_ci'],
            ['pareto_track', 'varchar(16)', 'varchar', 'YES', 'utf8mb4', 'utf8mb4_unicode_ci'],
            ['gates', 'longtext', 'longtext', 'NO', 'utf8mb4', 'utf8mb4_bin'],
            ['profitability', 'longtext', 'longtext', 'NO', 'utf8mb4', 'utf8mb4_bin'],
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
        return "CREATE TABLE `wp_bakata_stage2_result_v1` (\n"
            . "  `identity` char(64) COLLATE utf8mb4_bin NOT NULL,\n"
            . "  `gates` longtext NOT NULL CHECK (json_valid(`gates`)),\n"
            . "  `profitability` longtext NOT NULL CHECK (json_valid(`profitability`)),\n"
            . "  `record_payload` longtext NOT NULL\n"
            . ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci";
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

function installFailureMessage(Stage2FakeWpdb $db): ?string
{
    try {
        (new Store($db))->install();
    } catch (RuntimeException $e) {
        return $e->getMessage();
    }
    return null;
}

$existingDb = new Stage2FakeWpdb(true);
(new Store($existingDb))->install();
ck($existingDb->createCount() === 0, 'install() issues no CREATE when the table already exists');

$mismatchDb = new Stage2FakeWpdb(true, ['identity', 'bogus_column']);
ck(installFailureMessage($mismatchDb) === 'Incompatible stage-2 schema.', 'install() fails closed on an incompatible pre-existing schema');
ck($mismatchDb->createCount() === 0, 'install() issues no CREATE for an incompatible pre-existing table');

$absentDb = new Stage2FakeWpdb(false);
(new Store($absentDb))->install();
ck($absentDb->createCount() === 1, 'install() issues CREATE exactly once when the table is absent');
ck(str_contains($absentDb->queries[0] ?? '', 'CREATE TABLE IF NOT EXISTS `wp_bakata_stage2_result_v1`'), 'absent-table CREATE targets the result table');
ck(str_contains($absentDb->queries[0] ?? '', ') ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci'), 'absent-table CREATE pins the utf8mb4 table default');
ck($absentDb->checkCurrentQueryInQuery === [true], 'install() CREATE stays checked');
ck($absentDb->check_current_query === true && $absentDb->checkCurrentQuerySets === [], 'install() never assigns the current-query flag');

$charsetDb = new Stage2FakeWpdb(true);
$charsetDefs = Stage2FakeWpdb::exactColumnDefinitions();
foreach ($charsetDefs as &$def) {
    if ($def['COLUMN_NAME'] === 'stage1_status') {
        $def['CHARACTER_SET_NAME'] = 'ascii';
        $def['COLLATION_NAME'] = 'ascii_general_ci';
    }
}
unset($def);
$charsetDb->columnDefinitions = $charsetDefs;
ck(installFailureMessage($charsetDb) === 'Incompatible stage-2 schema: charset mismatch.', 'legacy mixed-charset table fails with the distinct charset message');
ck($charsetDb->createCount() === 0);

$metadataDb = new Stage2FakeWpdb(true);
$metadataDb->metadataFails = true;
$metadataMessage = installFailureMessage($metadataDb);
ck($metadataMessage === 'Stage-2 schema metadata read failed.', 'metadata query failure throws the distinct metadata message');
ck($metadataMessage !== 'Incompatible stage-2 schema.', 'metadata failure is not conflated with an incompatible schema');

$jsonDb = new Stage2FakeWpdb(true);
$jsonDb->createTableSql = "CREATE TABLE `wp_bakata_stage2_result_v1` (\n"
    . "  `gates` longtext NOT NULL CHECK (json_valid(`gates`)),\n"
    . "  `profitability` longtext NOT NULL\n"
    . ") ENGINE=InnoDB";
ck(installFailureMessage($jsonDb) === 'Incompatible stage-2 schema: JSON definition mismatch.', 'missing profitability json_valid CHECK fails with the distinct JSON message');

$typeDb = new Stage2FakeWpdb(true);
$typeDefs = Stage2FakeWpdb::exactColumnDefinitions();
foreach ($typeDefs as &$tdef) {
    if ($tdef['COLUMN_NAME'] === 'opportunity') {
        $tdef['COLUMN_TYPE'] = 'decimal(6,2)';
    }
}
unset($tdef);
$typeDb->columnDefinitions = $typeDefs;
ck(installFailureMessage($typeDb) === 'Incompatible stage-2 schema: column definition mismatch.', 'DECIMAL width deviation fails as column definition mismatch');

$extraColDb = new Stage2FakeWpdb(true);
$extraDefs = Stage2FakeWpdb::exactColumnDefinitions();
foreach ($extraDefs as &$edef) {
    if ($edef['COLUMN_NAME'] === 'evaluated_at') {
        $edef['EXTRA'] = 'auto_increment';
    }
}
unset($edef);
$extraColDb->columnDefinitions = $extraDefs;
ck(installFailureMessage($extraColDb) === 'Incompatible stage-2 schema: column definition mismatch.', 'EXTRA auto_increment fails closed as column definition mismatch');

$indexDb = new Stage2FakeWpdb(true);
$badIndexRows = Stage2FakeWpdb::exactIndexRows();
foreach ($badIndexRows as &$irow) {
    if ($irow['Key_name'] === 'stage2_risk') {
        $irow['Sub_part'] = 16;
    }
}
unset($irow);
$indexDb->indexRows = $badIndexRows;
ck(installFailureMessage($indexDb) === 'Incompatible stage-2 schema.', 'index prefix length fails closed as incompatible');

$uniqueDb = new Stage2FakeWpdb(true);
$uniqueIndexRows = Stage2FakeWpdb::exactIndexRows();
$uniqueIndexRows[] = ['Key_name' => 'bogus_unique', 'Seq_in_index' => 1, 'Column_name' => 'bos_version', 'Non_unique' => 0, 'Sub_part' => null];
$uniqueDb->indexRows = $uniqueIndexRows;
ck(installFailureMessage($uniqueDb) === 'Incompatible stage-2 schema: unexpected unique index.', 'unexpected UNIQUE index fails closed with its distinct message');
ck($uniqueDb->createCount() === 0);

$wrongUniqueDb = new Stage2FakeWpdb(true);
$wrongUniqueRows = Stage2FakeWpdb::exactIndexRows();
foreach ($wrongUniqueRows as &$wrow) {
    if ($wrow['Key_name'] === 'stage2_confidence') {
        $wrow['Non_unique'] = 0;
    }
}
unset($wrow);
$wrongUniqueDb->indexRows = $wrongUniqueRows;
ck(installFailureMessage($wrongUniqueDb) === 'Incompatible stage-2 schema.', 'expected index with wrong uniqueness fails closed');

$extraIndexDb = new Stage2FakeWpdb(true);
$extraIndexRows = Stage2FakeWpdb::exactIndexRows();
$extraIndexRows[] = ['Key_name' => 'extra_lookup', 'Seq_in_index' => 1, 'Column_name' => 'stage1_status', 'Non_unique' => 1, 'Sub_part' => null];
$extraIndexDb->indexRows = $extraIndexRows;
ck(installFailureMessage($extraIndexDb) === null && $extraIndexDb->createCount() === 0, 'extra non-unique index tolerated, no CREATE');

$nativeJsonDb = new Stage2FakeWpdb(true);
$nativeJsonDefs = Stage2FakeWpdb::exactColumnDefinitions();
foreach ($nativeJsonDefs as &$jdef) {
    if (in_array($jdef['COLUMN_NAME'], ['gates', 'profitability'], true)) {
        $jdef['COLUMN_TYPE'] = 'json';
        $jdef['DATA_TYPE'] = 'json';
        $jdef['CHARACTER_SET_NAME'] = null;
        $jdef['COLLATION_NAME'] = null;
    }
}
unset($jdef);
$nativeJsonDb->columnDefinitions = $nativeJsonDefs;
ck(installFailureMessage($nativeJsonDb) === null && $nativeJsonDb->createCount() === 0, 'native json column types accepted without CREATE');
echo "install PASS\n";

// --- prodUpsert() against the fake $wpdb (VALUES(), chunking, failures) ----------
function fabricatedStage2DbRow(int $i): array
{
    $identity = hash('sha256', 'stage2-prod-upsert-' . $i);
    return Store::rowFromRecord([
        'schema' => 'bakata-stage2-result-v1',
        'identity' => $identity,
        'prequal_evaluation_id' => hash('sha256', 'eval-' . $i),
        'prequal_config_sha256' => hash('sha256', 'prequal-cfg'),
        'prequal_rules_version' => 'prequal-1.1.0',
        'population_sha256' => hash('sha256', 'population'),
        'stage2_config_sha256' => hash('sha256', 'stage2-cfg'),
        'bos_version' => 'bos-1.0.0',
        'stage1_status' => 'apto',
        'indexes' => ['O' => 53.33, 'C' => 90.0, 'R' => 40.0],
        'opportunity' => 53.33,
        'confidence' => 90.0,
        'risk' => 40.0,
        'pareto_layer' => 1,
        'pareto_stratum' => 'hogar',
        'pareto_track' => 'stock_known',
        'pareto' => ['layer' => 1, 'stratum' => 'hogar', 'track' => 'stock_known'],
        'gates' => ['G0' => true, 'G1' => 'not_configured', 'G2' => 'not_configured'],
        'profitability' => ['base' => ['status' => 'computed']],
        'category_key' => hash('sha256', 'hogar'),
        'provider_key' => '1',
        'evaluated_at' => STAGE2_T0,
        'commercial_authorized' => false,
    ]);
}

function prodUpsertViaReflection(Stage2FakeWpdb $db, array $rows): ?string
{
    try {
        $method = new ReflectionMethod(Store::class, 'prodUpsert');
        $method->invoke(new Store($db), $rows);
    } catch (RuntimeException $e) {
        return $e->getMessage();
    }
    return null;
}

$prodRows = [];
$prodIds = [];
for ($i = 0; $i < 250; ++$i) {
    $prodRow = fabricatedStage2DbRow($i);
    $prodRows[] = $prodRow;
    $prodIds[] = $prodRow['identity'];
}
$prodDb = new Stage2FakeWpdb(true);
ck(prodUpsertViaReflection($prodDb, $prodRows) === null, 'prod upsert of 250 fabricated rows succeeds');
$upsertStmts = $prodDb->upsertQueries();
ck(count($upsertStmts) === 3, '250-row prod upsert produces 3 INSERT statements');
$chunkSizes = [];
foreach ($upsertStmts as $stmt) {
    ck(str_contains($stmt, '=VALUES('), 'prod upsert uses VALUES() update syntax (MariaDB-compatible)');
    ck(!str_contains($stmt, 'baeval_new'), 'prod upsert uses no MySQL-only row alias');
    ck(str_contains($stmt, '`prequal_evaluation_id`=VALUES(`prequal_evaluation_id`)'), 'VALUES() form updates prequal_evaluation_id');
    ck(str_contains($stmt, '`record_payload`=VALUES(`record_payload`)'), 'VALUES() form updates record_payload');
    ck(!str_contains($stmt, '`identity`=VALUES('), 'VALUES() form leaves the identity PK out of the update list');
    ck(str_contains($stmt, "'53.33'"), 'DECIMAL indexes are written as 2dp numeric strings');
    $inStmt = 0;
    foreach ($prodIds as $uid) {
        if (str_contains($stmt, "'" . $uid . "'")) {
            ++$inStmt;
        }
    }
    $chunkSizes[] = $inStmt;
}
ck($chunkSizes === [100, 100, 50], 'prod upsert chunks 250 rows as 100/100/50');
ck($prodDb->checkCurrentQueryInQuery === [true, true, true], 'prod upsert never lowers the current-query check during INSERTs');
ck($prodDb->check_current_query === true && $prodDb->checkCurrentQuerySets === [], 'prod upsert assigns the current-query flag zero times');

$failDb = new Stage2FakeWpdb(true);
$failDb->failOnQueryNumber = 1;
$failDb->forcedLastError = "1406 Data too long for column 'opportunity' at row 1";
ck(prodUpsertViaReflection($failDb, [fabricatedStage2DbRow(9999)])
    === "Stage-2 result write failed: 1406 Data too long for column 'opportunity' at row 1", 'prod upsert surfaces the sanitized last_error');
ck(count($failDb->upsertQueries()) === 1 && $failDb->checkCurrentQuerySets === []);

$controlDb = new Stage2FakeWpdb(true);
$controlDb->failOnQueryNumber = 1;
$controlDb->forcedLastError = "1406\x00 Data\x1F too\x7Flong\ncategory\r\n";
$controlMsg = prodUpsertViaReflection($controlDb, [fabricatedStage2DbRow(9998)]);
ck($controlMsg === 'Stage-2 result write failed: 1406 Data toolongcategory', 'control characters are stripped from last_error');
ck(is_string($controlMsg) && preg_match('/[\x00-\x1F\x7F]/', $controlMsg) !== 1, 'surfaced message carries no control characters');

$longDb = new Stage2FakeWpdb(true);
$longDb->failOnQueryNumber = 1;
$longDb->forcedLastError = str_repeat('á', 400);
ck(prodUpsertViaReflection($longDb, [fabricatedStage2DbRow(9997)])
    === 'Stage-2 result write failed: ' . str_repeat('á', 300), '>300-char last_error is truncated at 300 characters (mb-safe)');

$emptyDb = new Stage2FakeWpdb(true);
$emptyDb->failOnQueryNumber = 1;
$emptyDb->forcedLastError = '';
ck(prodUpsertViaReflection($emptyDb, [fabricatedStage2DbRow(9996)])
    === 'Stage-2 result write failed: unknown', 'empty last_error surfaces as unknown');

// Args-empty branch (all columns NULL -> no prepare args) via reflection.
$emptyArgsDb = new Stage2FakeWpdb(true);
$emptyRow = array_map(static fn(mixed $v): mixed => null, fabricatedStage2DbRow(0));
ck(prodUpsertViaReflection($emptyArgsDb, [$emptyRow]) === null);
ck(count($emptyArgsDb->upsertQueries()) === 1 && $emptyArgsDb->checkCurrentQueryInQuery === [true] && $emptyArgsDb->checkCurrentQuerySets === [], 'args-empty path also never touches the flag');
echo "prod upsert PASS\n";

echo "Commercial stage-2 persistence PASS (" . $GLOBALS['ck_count'] . " assertions)\n";

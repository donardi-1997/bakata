<?php
declare(strict_types=1);

$GLOBALS['ck_count'] = 0;
$GLOBALS['records'] = [];
if (!function_exists('get_option')) {
    function get_option(string $option, mixed $default = false): mixed
    {
        return $GLOBALS['__prequal_option_stub'] ?? $default;
    }
}
require __DIR__ . '/../wp-content/plugins/bakata-core/src/Intelligence/CommercialPrequalification.php';

use Bakata\Core\Intelligence\CommercialPrequalification as Prequal;

const ASOF = 1796830000;

function ck(bool $ok): void
{
    ++$GLOBALS['ck_count'];
    if (!$ok) {
        throw new RuntimeException('Assertion failed');
    }
}

function obsAt(int $ts): string
{
    return gmdate('Y-m-d\TH:i:s', $ts) . '.000Z';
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

function fixtureRow(array $payload, string $observedAt, ?string $identity = null): array
{
    $identity ??= hash('sha256', (string) json_encode([(string) ($payload['store'] ?? ''), (string) ($payload['external_id'] ?? '')]));
    return [
        'identity' => $identity,
        'observed_at' => $observedAt,
        'digest' => hash('sha256', (string) json_encode($payload, JSON_UNESCAPED_UNICODE)),
        'payload' => $payload,
    ];
}

function norm(array $over = [], ?int $ts = null, ?string $observedAt = null, ?string $identity = null): array
{
    return Prequal::normalize(fixtureRow(basePayload($over), $observedAt ?? obsAt($ts ?? ASOF - 3600), $identity));
}

function ev(array $over = [], ?int $ts = null, ?array $cfg = null, array $batch = [], ?string $observedAt = null, ?string $identity = null): array
{
    $record = Prequal::evaluate(norm($over, $ts, $observedAt, $identity), $cfg ?? Prequal::defaultConfig(), ASOF, $batch);
    $GLOBALS['records'][] = $record;
    return $record;
}

function codesOf(array $record): array
{
    return array_column($record['reasons'], 'code');
}

function reasonOf(array $record, string $code): ?array
{
    foreach ($record['reasons'] as $reason) {
        if ($reason['code'] === $code) {
            return $reason;
        }
    }
    return null;
}

function hasCode(array $record, string $code): bool
{
    return reasonOf($record, $code) !== null;
}

$def = Prequal::defaultConfig();

// --- normalize(): shape mapping, categories, strict types -------------------
$n = norm();
ck($n['categories'] === ['Hogar', 'Camping']);
ck($n['display_price'] === 7000 && $n['suggested_price'] === 80000 && $n['display_stock'] === 50);
ck($n['observed_ts'] === ASOF - 3600);
ck($n['supplier_store_id'] === '1');
ck(norm(['category' => ' Hogar ,Hogar, Camping ,'])['categories'] === ['Hogar', 'Camping']);
ck(norm(['category' => [' Hogar ', 'Camping', 'Hogar', '']])['categories'] === ['Hogar', 'Camping']);
ck(norm(['category' => ['Hogar, Camping']])['categories'] === ['Hogar, Camping']);
ck(norm(['category' => ''])['categories'] === []);
$trimmed = norm(['title' => '  Producto  ', 'store' => ' Tienda ', 'sku' => ' SKU-9 ', 'warehouse' => ' Bodega ']);
ck($trimmed['title'] === 'Producto' && $trimmed['store'] === 'Tienda' && $trimmed['sku'] === 'SKU-9' && $trimmed['warehouse'] === 'Bodega');
ck(norm(['sku' => ''])['sku'] === null && norm(['warehouse' => ''])['warehouse'] === null);
ck(norm(['display_stock' => null])['display_stock'] === null && norm(['display_stock' => 0])['display_stock'] === 0);
$noSupplier = basePayload();
unset($noSupplier['supplier_store_id']);
ck(Prequal::normalize(fixtureRow($noSupplier, obsAt(ASOF - 3600)))['supplier_store_id'] === null);
$badDate = norm([], null, 'not-a-date');
ck($badDate['observed_ts'] === null && $badDate['observed_at'] === 'not-a-date');
echo "normalize shape mapping PASS\n";

// --- apto baseline and record shape ------------------------------------------
$apt = ev();
ck($apt['status'] === 'apto' && $apt['reasons'] === []);
ck(array_keys($apt) === ['evaluation_id', 'identity', 'candidate_id', 'external_id', 'sku', 'store', 'supplier_store_id', 'warehouse', 'categories', 'status', 'status_detail', 'reasons', 'rules_version', 'config_sha256', 'evaluated_at', 'data_ref', 'input_snapshot_sha256', 'batch_context', 'reconsider_when', 'commercial_authorized', 'coverage_verified']);
ck($apt['candidate_id'] === 'observed:dropify:' . $apt['identity']);
ck(array_keys($apt['status_detail']) === ['primary_class', 'missing_data', 'confirmed_restriction', 'unverified_risk']);
ck($apt['status_detail'] === ['primary_class' => null, 'missing_data' => [], 'confirmed_restriction' => [], 'unverified_risk' => []]);
ck(array_keys($apt['data_ref']) === ['source', 'identity', 'observed_at', 'payload_sha256', 'supersedes_observed_at']);
ck($apt['data_ref']['source'] === 'visible_catalog' && $apt['data_ref']['supersedes_observed_at'] === null);
ck($apt['data_ref']['observed_at'] === obsAt(ASOF - 3600));
ck($apt['reconsider_when'] === ['new_observation']);
ck($apt['evaluated_at'] === ASOF && $apt['rules_version'] === 'prequal-1.1.0');
ck($apt['commercial_authorized'] === false && $apt['coverage_verified'] === false);
ck(!hasCode($apt, 'categoria_ausente'));
echo "apto baseline and record shape PASS\n";

// --- each rule fires / does not fire -----------------------------------------
$ident = ev(['external_id' => '']);
ck(hasCode($ident, 'identidad_invalida') && reasonOf($ident, 'identidad_invalida')['severity'] === 'blocking' && reasonOf($ident, 'identidad_invalida')['failure_class'] === 'missing_data');
ck(hasCode(ev([], null, null, [], null, ''), 'identidad_invalida'));
$titled = ev(['title' => '']);
ck(hasCode($titled, 'titulo_ausente') && hasCode($titled, 'identidad_invalida') && reasonOf($titled, 'titulo_ausente')['severity'] === 'blocking');
$stored = ev(['store' => '']);
ck(hasCode($stored, 'tienda_ausente') && hasCode($stored, 'identidad_invalida'));

$badDateRec = ev([], null, null, [], 'not-a-date');
ck(hasCode($badDateRec, 'observacion_invalida') && !hasCode($badDateRec, 'observacion_caducada') && !hasCode($badDateRec, 'observacion_futura') && !hasCode($badDateRec, 'observacion_muy_antigua'));
ck(reasonOf($badDateRec, 'observacion_invalida')['severity'] === 'blocking' && reasonOf($badDateRec, 'observacion_invalida')['failure_class'] === 'missing_data');
ck(hasCode(ev([], ASOF + 301), 'observacion_futura'));
ck(!hasCode(ev([], ASOF + 300), 'observacion_futura'));
ck(hasCode(ev([], ASOF - 86401), 'observacion_caducada'));
ck(!hasCode(ev([], ASOF - 86400), 'observacion_caducada'));
$veryOld = ev([], ASOF - 604801);
ck(hasCode($veryOld, 'observacion_muy_antigua') && hasCode($veryOld, 'observacion_caducada') && reasonOf($veryOld, 'observacion_muy_antigua')['severity'] === 'observation');
ck(!hasCode(ev([], ASOF - 604800), 'observacion_muy_antigua'));

$priceNull = ev(['display_price' => null]);
ck(hasCode($priceNull, 'precio_mostrado_ausente') && !hasCode($priceNull, 'precio_mostrado_cero'));
$priceZero = ev(['display_price' => 0]);
ck(hasCode($priceZero, 'precio_mostrado_cero') && !hasCode($priceZero, 'precio_mostrado_ausente') && reasonOf($priceZero, 'precio_mostrado_cero')['failure_class'] === 'missing_data');
$sugNull = ev(['suggested_price' => null]);
ck(hasCode($sugNull, 'precio_sugerido_ausente') && !hasCode($sugNull, 'precio_sugerido_cero'));
$sugZero = ev(['suggested_price' => 0]);
ck(hasCode($sugZero, 'precio_sugerido_cero') && !hasCode($sugZero, 'sugerido_fuera_de_rango') && !hasCode($sugZero, 'sin_margen_sugerido'));

$eq = ev(['display_price' => 80000, 'suggested_price' => 80000]);
ck(hasCode($eq, 'sin_margen_sugerido') && reasonOf($eq, 'sin_margen_sugerido')['detail']['relation'] === 'eq' && reasonOf($eq, 'sin_margen_sugerido')['failure_class'] === 'confirmed_restriction');
ck($eq['status'] === 'descartado_temporal' && in_array('price_updated', $eq['reconsider_when'], true));
$lt = ev(['display_price' => 120000, 'suggested_price' => 80000]);
ck(hasCode($lt, 'sin_margen_sugerido') && reasonOf($lt, 'sin_margen_sugerido')['detail']['relation'] === 'lt' && $lt['status'] === 'descartado_temporal' && !hasCode($lt, 'diferencia_insuficiente'));
$diff = ev(['display_price' => 70000, 'suggested_price' => 80000]);
ck(hasCode($diff, 'diferencia_insuficiente') && !hasCode($diff, 'sin_margen_sugerido'));
ck(reasonOf($diff, 'diferencia_insuficiente')['observed_value'] === 10000 && reasonOf($diff, 'diferencia_insuficiente')['threshold'] === 23000 && reasonOf($diff, 'diferencia_insuficiente')['failure_class'] === 'unverified_risk');
ck($diff['status'] === 'en_observacion' && $diff['status_detail']['primary_class'] === 'unverified_risk');
ck(!hasCode(ev(['display_price' => 50000, 'suggested_price' => 73000]), 'diferencia_insuficiente'));
ck(hasCode(ev(['display_price' => 50001, 'suggested_price' => 73000]), 'diferencia_insuficiente'));

$below = ev(['display_price' => 5000, 'suggested_price' => 30000]);
ck(hasCode($below, 'sugerido_fuera_de_rango') && reasonOf($below, 'sugerido_fuera_de_rango')['detail']['side'] === 'below');
$above = ev(['display_price' => 100000, 'suggested_price' => 200000]);
ck(hasCode($above, 'sugerido_fuera_de_rango') && reasonOf($above, 'sugerido_fuera_de_rango')['detail']['side'] === 'above');
ck(ev(['display_price' => 5000, 'suggested_price' => 32700])['status'] === 'apto');
ck(ev(['display_price' => 60000, 'suggested_price' => 90000])['status'] === 'apto');

$stockNull = ev(['display_stock' => null]);
ck(hasCode($stockNull, 'stock_desconocido') && !hasCode($stockNull, 'stock_cero') && !hasCode($stockNull, 'stock_bajo'));
ck(reasonOf($stockNull, 'stock_desconocido')['failure_class'] === 'missing_data' && $stockNull['status'] === 'en_observacion');
ck(hasCode(ev(['display_stock' => -5]), 'stock_desconocido'));
$stockZero = ev(['display_stock' => 0]);
ck(hasCode($stockZero, 'stock_cero') && !hasCode($stockZero, 'stock_bajo') && reasonOf($stockZero, 'stock_cero')['failure_class'] === 'confirmed_restriction');
ck($stockZero['status'] === 'descartado_temporal' && in_array('stock_positive', $stockZero['reconsider_when'], true));
ck(hasCode(ev(['display_stock' => 1]), 'stock_bajo') && hasCode(ev(['display_stock' => 28]), 'stock_bajo'));
ck(ev(['display_stock' => 29])['status'] === 'apto');
ck(reasonOf(ev(['display_stock' => 28]), 'stock_bajo')['severity'] === 'observation');

ck(hasCode(ev(['category' => '']), 'categoria_ausente') && reasonOf(ev(['category' => '']), 'categoria_ausente')['failure_class'] === 'missing_data');
ck(hasCode(ev(['category' => []]), 'categoria_ausente') && hasCode(ev(['category' => ' , ,']), 'categoria_ausente'));
ck(hasCode(ev(['warehouse' => '']), 'bodega_ausente'));
ck(hasCode(ev(['sku' => '']), 'sku_ausente'));

$dup = ev([], null, null, ['sku_duplicate_count' => 3]);
ck(hasCode($dup, 'sku_duplicado_sospechoso') && reasonOf($dup, 'sku_duplicado_sospechoso')['observed_value'] === 3 && reasonOf($dup, 'sku_duplicado_sospechoso')['threshold'] === 2);
ck($dup['batch_context'] === ['sku_duplicate_count' => 3] && $dup['status'] === 'en_observacion');
ck(!hasCode(ev([], null, null, ['sku_duplicate_count' => 2]), 'sku_duplicado_sospechoso'));
$dupEmpty = ev(['sku' => ''], null, null, ['sku_duplicate_count' => 99]);
ck(!hasCode($dupEmpty, 'sku_duplicado_sospechoso') && hasCode($dupEmpty, 'sku_ausente'));

$multi = ev(['display_stock' => 0, 'display_price' => null, 'category' => '']);
$sorted = codesOf($multi);
$copy = $sorted;
sort($copy, SORT_STRING);
ck($sorted === $copy);
ck(array_keys(reasonOf($multi, 'stock_cero')) === ['code', 'label_es', 'severity', 'failure_class', 'observed_value', 'threshold', 'unit', 'detail', 'message_es']);
ck(reasonOf($multi, 'stock_cero')['message_es'] !== '' && reasonOf($multi, 'diferencia_insuficiente') === null);
echo "rule catalog fires/not PASS\n";

// --- freshness shield ---------------------------------------------------------
$staleZero = ev(['display_stock' => 0], ASOF - 90000);
ck($staleZero['status'] === 'en_observacion');
ck(reasonOf($staleZero, 'stock_cero')['detail']['downgraded_by_freshness'] === true);
ck(in_array('stock_cero', $staleZero['status_detail']['confirmed_restriction'], true));
ck($staleZero['status_detail']['primary_class'] === 'missing_data');
$futureZero = ev(['display_stock' => 0], ASOF + 3600);
ck($futureZero['status'] === 'en_observacion' && reasonOf($futureZero, 'stock_cero')['detail']['downgraded_by_freshness'] === true);
$staleMargin = ev(['display_price' => 80000, 'suggested_price' => 80000], ASOF - 90000);
ck($staleMargin['status'] === 'en_observacion' && reasonOf($staleMargin, 'sin_margen_sugerido')['detail'] === ['relation' => 'eq', 'downgraded_by_freshness' => true]);
ck(!isset(reasonOf($stockZero, 'stock_cero')['detail']['downgraded_by_freshness']));
$invalidZero = ev(['display_stock' => 0], null, null, [], 'not-a-date');
ck(reasonOf($invalidZero, 'stock_cero')['detail'] === [] && $invalidZero['status'] === 'descartado_temporal');
echo "freshness shield PASS\n";

// --- determinism --------------------------------------------------------------
$baseNorm = norm();
$r1 = Prequal::evaluate($baseNorm, $def, ASOF);
$r2 = Prequal::evaluate($baseNorm, $def, ASOF);
ck($r1 === $r2);
$shuffled = [
    'provisional' => ['min_spread_cop' => true, 'max_suggested_cop' => true, 'min_suggested_cop' => true, 'min_stock' => true],
    'outliers' => ['enabled' => false],
    'duplicates' => ['min_sku_count' => 2],
    'freshness' => ['future_skew_seconds' => 300, 'very_old_seconds' => 604800, 'max_age_seconds' => 86400],
    'thresholds' => ['min_spread_cop' => 23000, 'max_suggested_cop' => 90000, 'min_suggested_cop' => 32700, 'min_stock' => 29],
    'rules_version' => 'prequal-1.1.0',
    'schema' => 'bakata-prequal-rules-v1',
];
ck(Prequal::validateConfig($shuffled) === $def);
ck(Prequal::evaluate($baseNorm, $shuffled, ASOF) === $r1);
ck(Prequal::evaluate($baseNorm, $def, ASOF + 10)['evaluation_id'] !== $r1['evaluation_id']);
ck(Prequal::evaluate(norm(['title' => 'Otro producto']), $def, ASOF)['input_snapshot_sha256'] !== $r1['input_snapshot_sha256']);
ck($r1['data_ref']['payload_sha256'] === $baseNorm['digest']);
echo "determinism PASS\n";

// --- config validation and hashing -------------------------------------------
ck(Prequal::validateConfig($def) === $def);
$custom = $def;
$custom['thresholds']['min_stock'] = 5;
ck(Prequal::validateConfig($custom) === $custom);
$invalids = [];
$b = $def; $b['extra'] = 1; $invalids[] = $b;
$b = $def; unset($b['outliers']); $invalids[] = $b;
$b = $def; $b['thresholds']['extra'] = 1; $invalids[] = $b;
$b = $def; unset($b['provisional']['min_stock']); $invalids[] = $b;
$b = $def; $b['thresholds']['min_suggested_cop'] = 90001; $invalids[] = $b;
$b = $def; $b['thresholds']['min_stock'] = 29.0; $invalids[] = $b;
$b = $def; $b['thresholds']['min_stock'] = '29'; $invalids[] = $b;
$b = $def; $b['thresholds']['min_stock'] = true; $invalids[] = $b;
$b = $def; $b['thresholds']['min_stock'] = -1; $invalids[] = $b;
$b = $def; $b['thresholds']['max_suggested_cop'] = 10000000001; $invalids[] = $b;
$b = $def; $b['freshness']['max_age_seconds'] = 59; $invalids[] = $b;
$b = $def; $b['freshness']['max_age_seconds'] = 2592001; $invalids[] = $b;
$b = $def; $b['freshness']['future_skew_seconds'] = -1; $invalids[] = $b;
$b = $def; $b['freshness']['very_old_seconds'] = 3600; $invalids[] = $b;
$b = $def; $b['duplicates']['min_sku_count'] = 0; $invalids[] = $b;
$b = $def; $b['rules_version'] = 'prequal-1.0'; $invalids[] = $b;
$b = $def; $b['rules_version'] = 'release-1.0.0'; $invalids[] = $b;
$b = $def; $b['rules_version'] = 100; $invalids[] = $b;
$b = $def; $b['schema'] = 'other'; $invalids[] = $b;
$b = $def; $b['outliers']['enabled'] = 'false'; $invalids[] = $b;
$b = $def; $b['provisional']['min_stock'] = 1; $invalids[] = $b;
$b = $def; $b['thresholds'] = 'nope'; $invalids[] = $b;
foreach ($invalids as $invalid) {
    ck(Prequal::validateConfig($invalid) === null);
}
ck(Prequal::validateConfig(null) === null && Prequal::validateConfig('x') === null && Prequal::validateConfig(42) === null);
ck(Prequal::configSha256($shuffled) === Prequal::configSha256($def));
ck(Prequal::configSha256($custom) !== Prequal::configSha256($def));
ck(preg_match('/\A[a-f0-9]{64}\z/D', Prequal::configSha256($def)) === 1);
echo "config validation PASS (" . count($invalids) . " invalid mutations)\n";

// --- loadConfig with stubbed get_option ---------------------------------------
$GLOBALS['__prequal_option_stub'] = json_encode($def);
ck(Prequal::loadConfig() === $def);
$GLOBALS['__prequal_option_stub'] = json_encode($shuffled);
ck(Prequal::loadConfig() === $def);
$GLOBALS['__prequal_option_stub'] = 'not-json';
ck(Prequal::loadConfig() === null);
$GLOBALS['__prequal_option_stub'] = '';
ck(Prequal::loadConfig() === null);
$GLOBALS['__prequal_option_stub'] = false;
ck(Prequal::loadConfig() === null);
$GLOBALS['__prequal_option_stub'] = json_encode(['bogus' => 1]);
ck(Prequal::loadConfig() === null);
$GLOBALS['__prequal_option_stub'] = false;
echo "loadConfig PASS\n";

// --- simulate ------------------------------------------------------------------
$rows = [
    norm(['external_id' => '101']),
    norm(['external_id' => '102', 'sku' => 'DUP-SKU']),
    norm(['external_id' => '103', 'display_stock' => 0]),
    norm(['external_id' => '104', 'display_stock' => null]),
    norm(['external_id' => '105', 'display_price' => 70000, 'suggested_price' => 80000]),
    norm(['external_id' => '106', 'display_stock' => 0], ASOF - 90000),
];
$batchFor = static fn(array $row): array => ['sku_duplicate_count' => (($row['sku'] ?? null) === 'DUP-SKU') ? 3 : 0];
$sim = Prequal::simulate($rows, $def, ASOF, $batchFor);
ck(array_keys($sim) === ['config_sha256', 'rules_version', 'counts_by_status', 'counts_by_reason', 'apto_identities']);
ck(!array_key_exists('records', $sim));
ck($sim['counts_by_status'] === ['apto' => 1, 'en_observacion' => 4, 'descartado_temporal' => 1]);
ck($sim['counts_by_reason']['stock_cero'] === 2 && $sim['counts_by_reason']['observacion_caducada'] === 1);
ck($sim['counts_by_reason']['diferencia_insuficiente'] === 1 && $sim['counts_by_reason']['sku_duplicado_sospechoso'] === 1 && $sim['counts_by_reason']['stock_desconocido'] === 1);
ck(array_sum($sim['counts_by_reason']) === 6);
ck($sim['apto_identities'] === [$rows[0]['identity']]);
ck($sim['config_sha256'] === Prequal::configSha256($def) && $sim['rules_version'] === 'prequal-1.1.0');

$twoApto = [norm(['external_id' => '201']), norm(['external_id' => '202'])];
ck(count(Prequal::simulate($twoApto, $def, ASOF)['apto_identities']) === 2);
ck(count(Prequal::simulate($twoApto, $def, ASOF, null, 1)['apto_identities']) === 1);
ck(Prequal::simulate($twoApto, $def, ASOF, null, 0)['apto_identities'] === []);

$strictCfg = $def;
$strictCfg['thresholds']['min_stock'] = 100;
$simStrict = Prequal::simulate([norm(['external_id' => '301'])], $strictCfg, ASOF);
ck($simStrict['counts_by_status'] === ['apto' => 0, 'en_observacion' => 1, 'descartado_temporal' => 0]);
ck($simStrict['counts_by_reason']['stock_bajo'] === 1 && $simStrict['config_sha256'] !== Prequal::configSha256($def));
$simBadCfg = Prequal::simulate([norm(['external_id' => '302'])], ['bogus' => 1], ASOF);
ck($simBadCfg['counts_by_status']['apto'] === 1 && $simBadCfg['config_sha256'] === Prequal::configSha256($def));
echo "simulate PASS\n";

// --- global invariants over every evaluated record -----------------------------
foreach ($GLOBALS['records'] as $record) {
    ck($record['commercial_authorized'] === false && $record['coverage_verified'] === false);
    ck(!array_key_exists('score', $record) && !array_key_exists('band', $record) && !array_key_exists('total', $record));
    foreach ($record['reasons'] as $reason) {
        ck(!in_array($reason['code'], Prequal::EXPLICIT_NON_RULES, true));
        ck($reason['message_es'] !== '' && $reason['label_es'] !== '');
    }
    ck(in_array('new_observation', $record['reconsider_when'], true));
}
ck(Prequal::EXPLICIT_NON_RULES !== [] && count(Prequal::RULE_CODES) === 21);
echo "Commercial prequalification PASS (" . $GLOBALS['ck_count'] . " assertions, " . count($GLOBALS['records']) . " records)\n";

<?php
declare(strict_types=1);

require __DIR__ . '/../wp-content/plugins/bakata-core/src/Intelligence/CommercialProfitability.php';
require __DIR__ . '/../wp-content/plugins/bakata-core/src/Intelligence/CommercialCostDeclaration.php';

use Bakata\Core\Intelligence\CommercialCostDeclaration as Declaration;

$GLOBALS['ck_count'] = 0;
function ck(bool $ok, string $message): void
{
    ++$GLOBALS['ck_count'];
    if (!$ok) {
        throw new RuntimeException('Assertion failed: ' . $message);
    }
}

$blank = Declaration::buildConfig([], [], [], 'unknown');
ck(is_array($blank), 'blank skeleton is valid through the engine validator');
ck($blank['provisional'] === true, 'blank declaration remains provisional');
ck($blank['acquisition']['mode'] === 'unknown', 'blank acquisition mode is unknown');

$values = [
    'acquisition' => [
        'mode' => 'sale_price_payable',
        'platform_fee_pct_bps' => '250',
        'platform_fee_fixed_cop' => '1000',
    ],
    'logistics' => ['default' => [
        'outbound_cop' => '12000',
        'return_freight_cop' => 10000,
        'cod_fixed_cop' => 3000,
        'cod_pct_bps' => 300,
        'insurance_cop' => 2000,
    ]],
    'handling' => ['packaging_cop' => 2000, 'handling_cop' => '1500'],
    'prepaid_mix_bps' => 1000,
    'gateway' => ['pct_bps' => 285, 'fixed_cop' => 800],
    'scenarios' => [
        'conservative' => ['refusal_bps' => 3000, 'return_bps' => 1000, 'cac_cop_per_dispatched' => 30000, 'recovery_pct_bps' => 4000],
        'base' => ['refusal_bps' => 2000, 'return_bps' => 500, 'cac_cop_per_dispatched' => 5000, 'recovery_pct_bps' => 5000],
        'favorable' => ['refusal_bps' => 1500, 'return_bps' => 250, 'cac_cop_per_dispatched' => 2000, 'recovery_pct_bps' => 6000],
    ],
];
$warehouses = ['Bogota' => [
    'outbound_cop' => 9000, 'return_freight_cop' => 9000, 'cod_fixed_cop' => 2500,
    'cod_pct_bps' => 250, 'insurance_cop' => 1500,
]];
$costs = ['a' . str_repeat('0', 63) => 60000, 'external-1' => '61000'];
$full = Declaration::buildConfig($values, $warehouses, $costs, null, false);
ck(is_array($full), 'complete declaration validates with string form values');
ck($full['provisional'] === false, 'operator can explicitly clear provisional');
ck($full['logistics']['by_warehouse']['Bogota']['cod_pct_bps'] === 250, 'warehouse override is retained');
ck($full['acquisition_unit_costs_cop']['external-1'] === 61000, 'unit-cost map is retained');

$provenance = [
    'acquisition' => ['class' => 'verified_tariff', 'source_ref' => 'agreement-2026', 'captured_on' => '2026-12-16'],
    'logistics_default' => ['class' => 'verified_tariff', 'source_ref' => 'carrier-2026', 'captured_on' => '2026-12-16'],
    'logistics_by_warehouse' => ['class' => 'verified_tariff', 'source_ref' => 'carrier-bogota-2026', 'captured_on' => '2026-12-16'],
    'handling' => ['class' => 'estimate', 'note' => 'Internal packing worksheet'],
    'gateway' => ['class' => 'verified_tariff', 'source_ref' => 'gateway-2026', 'captured_on' => '2026-12-16'],
    'prepaid_mix' => ['class' => 'estimate'],
    'scenarios.conservative' => ['class' => 'assumption', 'note' => 'Scenario prior, not measured'],
    'scenarios.base' => ['class' => 'assumption'],
    'scenarios.favorable' => ['class' => 'assumption'],
];
$cleanProvenance = Declaration::validateProvenance($provenance);
ck(is_array($cleanProvenance), 'provenance classes validate independently from costs');
ck(Declaration::validateProvenance(['acquisition' => ['class' => 'verified_tariff']]) === null, 'verified tariff requires source and date');
ck(Declaration::validateProvenance(['acquisition' => ['class' => 'estimate', 'source_ref' => 'bad ref']]) === null, 'malformed provenance reference fails closed');
ck(Declaration::validateProvenance(['unknown' => ['class' => 'estimate']]) === null, 'unknown provenance group fails closed');
ck(is_array(Declaration::validateProvenance(['acquisition' => ['class' => 'verified_tariff', 'source_ref' => 'agreement-2026', 'captured_on' => ' 2026-12-16 ']])), 'provenance date is normalized at the boundary');
$envelope = Declaration::validateProvenanceEnvelope([
    'schema' => Declaration::SCHEMA,
    'profitability_config_sha256' => hash('sha256', 'profitability'),
    'groups' => $provenance,
]);
ck(is_array($envelope) && $envelope['groups']['acquisition']['class'] === 'verified_tariff', 'provenance envelope binds a config hash');
ck(Declaration::validateProvenanceEnvelope(['schema' => 'wrong', 'profitability_config_sha256' => hash('sha256', 'x'), 'groups' => []]) === null, 'wrong provenance schema fails closed');

$coverage = Declaration::summarize($full, $cleanProvenance);
ck($coverage['groups_total'] === 9, 'all nine declaration groups are represented');
ck($coverage['groups']['acquisition']['class'] === 'verified_tariff', 'coverage retains provenance class');
ck($coverage['groups']['scenarios.base']['class'] === 'assumption', 'scenario class is distinct from tariff');
ck($coverage['groups']['logistics_by_warehouse']['total'] === 5, 'warehouse total counts the complete bundle');

ck(Declaration::decodeAdvancedMap('') === [], 'blank advanced map is empty');
ck(Declaration::decodeAdvancedMap('{}') === [], 'empty JSON object decodes to an empty map');
ck(Declaration::decodeAdvancedMap('[]') === [], 'empty JSON list is accepted as an empty map');
ck(Declaration::decodeAdvancedMap('{"Bogota": {"outbound_cop": 1}}') === ['Bogota' => ['outbound_cop' => 1]], 'object map decodes');
ck(Declaration::decodeAdvancedMap('[1,2]') === false, 'non-empty JSON list is rejected');
ck(Declaration::decodeAdvancedMap('not-json') === false, 'malformed JSON is rejected');

// The field catalogue must cover every leaf the engine skeleton expects,
// so a new engine field cannot be silently unsupported by the form.
$cataloguePaths = array_column(Declaration::fieldCatalogue(), 'path');
$skeleton = \Bakata\Core\Intelligence\CommercialProfitability::defaultConfig();
$expectedPaths = ['logistics.by_warehouse', 'acquisition_unit_costs_cop', 'prepaid_mix_bps', 'gateway.pct_bps', 'gateway.fixed_cop'];
foreach (['mode', 'platform_fee_pct_bps', 'platform_fee_fixed_cop'] as $field) {
    $expectedPaths[] = 'acquisition.' . $field;
}
foreach (array_keys($skeleton['logistics']['default']) as $field) {
    $expectedPaths[] = 'logistics.default.' . $field;
}
foreach (array_keys($skeleton['handling']) as $field) {
    $expectedPaths[] = 'handling.' . $field;
}
foreach (['conservative', 'base', 'favorable'] as $scenario) {
    foreach (array_keys($skeleton['scenarios'][$scenario]) as $field) {
        $expectedPaths[] = 'scenarios.' . $scenario . '.' . $field;
    }
}
foreach ($expectedPaths as $path) {
    ck(in_array($path, $cataloguePaths, true), 'field catalogue covers engine skeleton path ' . $path);
}

// The code proposal is exactly the documented one: same canonical hash.
$proposal = \Bakata\Core\Intelligence\CommercialProfitability::validateConfig(Declaration::initialProposal());
ck(is_array($proposal), 'initial proposal validates against the engine');
ck(\Bakata\Core\Intelligence\CommercialProfitability::configSha256($proposal) === 'd5467b1e94f32f74d20f486c0ef8b2fb36c6a63945387ff6ff90af4b1c39c5ad', 'initial proposal matches the documented configuration hash');
ck($proposal['provisional'] === true, 'initial proposal stays provisional');

$bad = $values;
$bad['acquisition']['platform_fee_pct_bps'] = '-1';
ck(Declaration::buildConfig($bad, [], [], null) === null, 'negative fee fails closed');
$bad = $values;
$bad['logistics']['default']['cod_pct_bps'] = 'not-a-number';
ck(Declaration::buildConfig($bad, [], [], null) === null, 'malformed logistics input fails closed');
$duplicateWarehouses = Declaration::buildConfig($values, [
    ' WH ' => $warehouses['Bogota'],
    'WH' => $warehouses['Bogota'],
], [], null);
ck($duplicateWarehouses === null, 'trim-colliding warehouse labels fail closed');
ck(Declaration::buildConfig([], [], [], 'unknown', false) === null, 'non-provisional blank declaration fails closed');
ck(Declaration::buildConfig([], [], [], 'unknown', '0') === null, 'non-boolean provisional input fails closed');

echo 'Commercial cost declaration contract PASS (' . $GLOBALS['ck_count'] . " assertions)\n";

<?php
declare(strict_types=1);

require __DIR__ . '/../wp-content/plugins/bakata-core/src/Intelligence/CommercialProfitability.php';

use Bakata\Core\Intelligence\CommercialProfitability as Profit;

$GLOBALS['ck_count'] = 0;
function ck(bool $ok): void
{
    ++$GLOBALS['ck_count'];
    if (!$ok) {
        throw new RuntimeException('Assertion failed');
    }
}

const ASOF = 1796830000;

/*
 * Base fixture (all hand arithmetic shown):
 *   P = display_price = 100000 (suggested 120000 is NEVER margin and is
 *   never read), declared unit = 60000,
 *   platform fee = bps(60000,250)=1500 + 1000 = 2500, C_acq = 62500.
 *   COD tariff = 3000 + bps(100000,300)=3000 + insurance 2000 = 8000.
 *   Prepaid 0 => gateway_fee 0 (flag), collection = 8000.
 *   CM_kept = 100000 - 62500 - 12000(out) - 8000 - 2000(pack) - CAC - 1500(hand)
 *   Loss_RTO = 12000 + 10000(ret) + 2000 + CAC + 1500
 *   Loss_postdel = 100000 - recovery + 10000 + 1500
 * Base (r=2000,q=500,cac=5000,recovery=5000bps):
 *   CM_kept=9000, Loss_RTO=30500, recovery=50000, Loss_postdel=61500.
 *   A = (9500*9000 - 500*61500)/10000 = 5475.
 *   E = (8000*5475 - 2000*30500)/10000 = -1720.
 *   CM0=14000, LossRTO0=25500, A0=10225, E0=3080.
 *   CAC_max = E0 / ((8000*9500 + 2000*10000)/10^8) = 3080/0.96 = 3208.33 -> 3208.
 *   r_star = 5475*10000/(5475+30500) = 54,750,000/35,975 = 1521.9 -> 1522.
 *   r_star simplified = 9000*10000/39500 = 2278.48 -> 2278.
 *   CAC/kept = 5000*10^8/(8000*9500) = 6578.9 -> 6579.
 */
function fullConfig(array $over = []): array
{
    $cfg = [
        'schema' => Profit::SCHEMA,
        'config_version' => 'profitability-1.0.0',
        'acquisition' => [
            'mode' => 'sale_price_payable',
            'platform_fee_pct_bps' => 250,
            'platform_fee_fixed_cop' => 1000,
        ],
        'acquisition_unit_costs_cop' => [],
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
    foreach ($over as $key => $value) {
        $cfg[$key] = $value;
    }
    return $cfg;
}

function product(array $over = []): array
{
    return array_merge([
        'identity' => 'id-1',
        'external_id' => '96',
        'sku' => 'SKU-1',
        'store' => 'Tienda uno',
        'title' => 'Producto ejemplo',
        'display_price' => 100000,
        'suggested_price' => 120000,
        'display_stock' => 50,
        'categories' => ['Hogar', 'Camping'],
        'warehouse' => 'Bodega central',
        'observed_ts' => ASOF - 3600,
        'declared_acquisition_cop' => 60000,
    ], $over);
}

// --- bps arithmetic rounding ---------------------------------------------------
ck(Profit::bpsAmount(100000, 250) === 2500);   // 2500.0 exact
ck(Profit::bpsAmount(999, 250) === 25);        // 24.975 -> 25
ck(Profit::bpsAmount(10001, 250) === 250);     // 250.025 -> 250
ck(Profit::bpsAmount(1000, 5) === 1);          // 0.5 tie away from zero -> 1
ck(Profit::bpsAmount(999, 5) === 0);           // 0.4995 -> 0
ck(Profit::bpsAmount(-1000, 5) === -1);        // -0.5 tie away from zero -> -1
ck(Profit::bpsAmount(0, 9999) === 0);
ck(Profit::divRoundHalfUp(5, 10) === 1);       // 0.5 -> 1
ck(Profit::divRoundHalfUp(4, 10) === 0);       // 0.4 -> 0
ck(Profit::divRoundHalfUp(-3, 2) === -2);      // -1.5 -> -2
ck(Profit::divRoundHalfUp(40125000, 10000) === 4013); // 4012.5 -> 4013
$threw = false;
try { Profit::bpsAmount(100, 10001); } catch (InvalidArgumentException) { $threw = true; }
ck($threw);
$threw = false;
try { Profit::divRoundHalfUp(1, 0); } catch (InvalidArgumentException) { $threw = true; }
ck($threw);
echo "bps rounding PASS\n";

// --- default config: skeleton, nothing invented ---------------------------------
$def = Profit::defaultConfig();
ck(Profit::validateConfig($def) === $def);
ck($def['acquisition']['mode'] === 'unknown' && $def['acquisition']['platform_fee_pct_bps'] === null);
ck($def['logistics']['default'] === ['outbound_cop' => null, 'return_freight_cop' => null, 'cod_fixed_cop' => null, 'cod_pct_bps' => null, 'insurance_cop' => null]);
ck($def['handling'] === ['packaging_cop' => null, 'handling_cop' => null]);
ck($def['scenarios']['base'] === ['refusal_bps' => null, 'return_bps' => null, 'cac_cop_per_dispatched' => null, 'recovery_pct_bps' => null]);
ck($def['prepaid_mix_bps'] === null && $def['gateway'] === null && $def['acquisition_unit_costs_cop'] === []);
ck($def['provisional'] === true);
$defOut = Profit::evaluate(product(), $def, ASOF);
ck(array_keys($defOut) === ['conservative', 'base', 'favorable']);
foreach ($defOut as $scenarioOut) {
    ck($scenarioOut['status'] === 'insufficient_cost_data');
    ck($scenarioOut['E_CM_ship_cop'] === null && $scenarioOut['CAC_max_cop'] === null && $scenarioOut['r_star_bps'] === null);
    ck(in_array('acquisition_cost_unknown', $scenarioOut['missing_codes'], true));
}
echo "default skeleton PASS\n";

// --- full-cost hand-computed scenarios --------------------------------------------
$cfg = fullConfig();
ck(Profit::validateConfig($cfg) === $cfg);
$all = Profit::evaluate(product(), $cfg, ASOF);
ck(array_keys($all) === ['conservative', 'base', 'favorable']);

$base = $all['base'];
ck(array_keys($base) === ['identity', 'scenario', 'status', 'components', 'missing_codes', 'flags', 'E_CM_ship_cop', 'CAC_max_cop', 'r_star_bps', 'cac_per_kept_cop', 'config_version', 'evaluated_at']);
ck($base['identity'] === 'id-1' && $base['scenario'] === 'base' && $base['status'] === 'computed');
ck($base['missing_codes'] === [] && $base['flags'] === ['gateway_zero_cod_only']);
ck($base['config_version'] === 'profitability-1.0.0' && $base['evaluated_at'] === ASOF);
$c = $base['components'];
ck($c['display_price_cop'] === 100000 && $c['refund_cop'] === 100000);
ck($c['acquisition_unit_cop'] === 60000 && $c['platform_fee_cop'] === 2500 && $c['acquisition_cop'] === 62500);
ck($c['outbound_cop'] === 12000 && $c['return_freight_cop'] === 10000 && $c['insurance_cop'] === 2000);
ck($c['cod_fee_cop'] === 8000 && $c['gateway_tariff_cop'] === null && $c['gateway_fee_cop'] === 0);
ck($c['cod_fee_expected_cop'] === 8000 && $c['collection_fee_expected_cop'] === 8000);
ck($c['packaging_cop'] === 2000 && $c['handling_cop'] === 1500);
ck($c['recovery_value_cop'] === 50000);
ck($c['CM_kept_cop'] === 9000 && $c['Loss_RTO_cop'] === 30500 && $c['Loss_postdel_cop'] === 61500);
ck($c['expected_cm_ship_cop'] === -1720 && $c['expected_cm_at_zero_cac_cop'] === 3080);
ck($c['cac_per_kept_cop'] === 6579 && $c['r_star_simplified_bps'] === 2278);
ck($base['E_CM_ship_cop'] === -1720 && $base['CAC_max_cop'] === 3208 && $base['r_star_bps'] === 1522);
ck($base['cac_per_kept_cop'] === 6579);

/*
 * Conservative (r=3000,q=1000,cac=8000,recovery 50%):
 *   CM=6000, LossRTO=33500, A=0.9*6000-0.1*61500=-750,
 *   E=0.7*(-750)-0.3*33500=-10575.
 *   E0: CM0=14000, A0=0.9*14000-6150=6450, E0=0.7*6450-0.3*25500=-3135.
 *   CAC_max=-3135/0.93=-3370.97->-3371 (flag nonpositive).
 *   r_star=-750*10000/32750=-229.01->-229 (flag negative).
 *   CAC/kept=8000/0.63=12698.41->12698.
 */
$cons = $all['conservative'];
ck($cons['status'] === 'computed');
ck($cons['components']['CM_kept_cop'] === 6000 && $cons['components']['Loss_RTO_cop'] === 33500);
ck($cons['E_CM_ship_cop'] === -10575 && $cons['CAC_max_cop'] === -3371 && $cons['r_star_bps'] === -229);
ck($cons['cac_per_kept_cop'] === 12698);
ck(in_array('cac_max_nonpositive', $cons['flags'], true));
ck(in_array('r_star_negative_no_feasible_rate', $cons['flags'], true));

/*
 * Favorable (r=1500,q=200,cac=3000,recovery 60%):
 *   CM=11000, LossRTO=28500, recovery=60000, LossPost=51500.
 *   A=0.98*11000-0.02*51500=9750.
 *   E=(8500*9750-1500*28500)/10000=4012.5->4013 (half away from zero).
 *   E0: A0=12690, E0=6961.5->6962. CAC_max=6962/0.983=7082.4->7082.
 *   r_star=9750*10000/38250=2549.02->2549. CAC/kept=3000/0.833=3601.44->3601.
 */
$fav = $all['favorable'];
ck($fav['status'] === 'computed');
ck($fav['components']['CM_kept_cop'] === 11000 && $fav['components']['Loss_postdel_cop'] === 51500);
ck($fav['components']['expected_cm_at_zero_cac_cop'] === 6962);
ck($fav['E_CM_ship_cop'] === 4013 && $fav['CAC_max_cop'] === 7082 && $fav['r_star_bps'] === 2549);
ck($fav['cac_per_kept_cop'] === 3601);
echo "full-cost scenarios PASS\n";

// evaluateScenario agrees with evaluate(); unknown scenario fails closed.
ck(Profit::evaluateScenario(product(), 'base', $cfg, ASOF) === $base);
$unknownScenario = Profit::evaluateScenario(product(), 'optimistic', $cfg, ASOF);
ck($unknownScenario['status'] === 'insufficient_cost_data' && $unknownScenario['missing_codes'] === ['scenario_unknown']);
ck($unknownScenario['components']['acquisition_cop'] === null && $unknownScenario['E_CM_ship_cop'] === null);

// Batch: product-major flat list.
$batch = Profit::evaluateBatch([
    product(),
    product(['identity' => 'id-2', 'external_id' => '97']),
    'not-a-row',
], $cfg, ASOF);
ck(count($batch) === 6);
ck($batch[0]['identity'] === 'id-1' && $batch[0]['scenario'] === 'conservative');
ck($batch[3]['identity'] === 'id-2' && $batch[3]['scenario'] === 'conservative');
ck($batch[5]['identity'] === 'id-2' && $batch[5]['scenario'] === 'favorable');
echo "evaluate shapes PASS\n";

// --- suggested/stock/categories never enter the economics -------------------------
$variant = product([
    'suggested_price' => 1,
    'display_stock' => null,
    'categories' => [],
    'title' => 'Otro titulo',
]);
ck(Profit::evaluate($variant, $cfg, ASOF) === $all);
$variant2 = product(['suggested_price' => 999999999, 'display_stock' => 0]);
ck(Profit::evaluate($variant2, $cfg, ASOF)['base'] === $base);
echo "spread-is-not-margin PASS\n";

// --- prepaid mix decomposition ------------------------------------------------------
/*
 * Mix 2000bps, gateway 299bps+900: tariff = 2990+900=3890.
 * gateway expected = bps(3890,2000)=778; cod expected = bps(8000,8000)=6400;
 * collection = 7178. CM = 100000-62500-12000-7178-2000-5000-1500 = 9822.
 * A = (9500*9822-500*61500)/10000 = 6255.9 -> 6256.
 * E = (8000*6256-2000*30500)/10000 = -1095.2 -> -1095.
 */
$prepaidCfg = fullConfig([
    'prepaid_mix_bps' => 2000,
    'gateway' => ['pct_bps' => 299, 'fixed_cop' => 900],
]);
$pre = Profit::evaluate(product(), $prepaidCfg, ASOF)['base'];
ck($pre['status'] === 'computed' && $pre['flags'] === []);
ck($pre['components']['gateway_tariff_cop'] === 3890);
ck($pre['components']['gateway_fee_cop'] === 778);
ck($pre['components']['cod_fee_expected_cop'] === 6400);
ck($pre['components']['collection_fee_expected_cop'] === 7178);
ck($pre['components']['CM_kept_cop'] === 9822);
ck($pre['E_CM_ship_cop'] === -1095);

// Mix > 0 without gateway tariff -> fail closed on that component only.
$noGw = Profit::evaluate(product(), fullConfig(['prepaid_mix_bps' => 2000, 'gateway' => null]), ASOF)['base'];
ck($noGw['status'] === 'insufficient_cost_data');
ck($noGw['components']['gateway_fee_cop'] === null && $noGw['components']['CM_kept_cop'] === null);
ck($noGw['components']['cod_fee_expected_cop'] === 6400);
ck(in_array('gateway_fee_unknown', $noGw['missing_codes'], true));
ck($noGw['E_CM_ship_cop'] === null && $noGw['CAC_max_cop'] === null && $noGw['r_star_bps'] === null);

// Null mix with declared gateway -> prepaid_mix_unknown.
$nullMix = Profit::evaluate(
    product(),
    fullConfig(['prepaid_mix_bps' => null, 'gateway' => ['pct_bps' => 299, 'fixed_cop' => 900]]),
    ASOF
)['base'];
ck(in_array('prepaid_mix_unknown', $nullMix['missing_codes'], true));
ck($nullMix['components']['gateway_tariff_cop'] === 3890 && $nullMix['components']['gateway_fee_cop'] === null);

// Null mix + null gateway = COD-only declared-empty (spec: null = no prepaid).
$codOnly = Profit::evaluate(product(), fullConfig(['prepaid_mix_bps' => null, 'gateway' => null]), ASOF)['base'];
ck($codOnly['status'] === 'computed' && $codOnly['components']['gateway_fee_cop'] === 0);
ck(in_array('gateway_zero_cod_only', $codOnly['flags'], true));
echo "prepaid decomposition PASS\n";

// --- warehouse override replaces the bundle wholesale ------------------------------
/*
 * Norte: out 15000, ret 12000, cod_fixed 3500 (+3000 pct on 100000 +2000 ins = 8500).
 * CM = 100000-62500-15000-8500-2000-5000-1500 = 5500.
 * LossRTO = 15000+12000+2000+5000+1500 = 35500.
 * LossPost = 50000+12000+1500 = 63500. A = 5225-3175 = 2050.
 * E = 0.8*2050 - 0.2*35500 = -5460.
 */
$whCfg = fullConfig();
$whCfg['logistics']['by_warehouse'] = [
    'Bodega norte' => [
        'outbound_cop' => 15000,
        'return_freight_cop' => 12000,
        'cod_fixed_cop' => 3500,
        'cod_pct_bps' => 300,
        'insurance_cop' => 2000,
    ],
];
$wh = Profit::evaluate(product(['warehouse' => 'Bodega norte']), $whCfg, ASOF)['base'];
ck($wh['components']['outbound_cop'] === 15000 && $wh['components']['cod_fee_cop'] === 8500);
ck($wh['components']['CM_kept_cop'] === 5500 && $wh['components']['Loss_RTO_cop'] === 35500);
ck($wh['components']['Loss_postdel_cop'] === 63500 && $wh['E_CM_ship_cop'] === -5460);

// Override with a null field does NOT inherit the default per-field.
$whCfgPartial = fullConfig();
$whCfgPartial['logistics']['by_warehouse'] = [
    'Bodega norte' => [
        'outbound_cop' => null,
        'return_freight_cop' => 12000,
        'cod_fixed_cop' => 3500,
        'cod_pct_bps' => 300,
        'insurance_cop' => 2000,
    ],
];
$whPartial = Profit::evaluate(product(['warehouse' => 'Bodega norte']), $whCfgPartial, ASOF)['base'];
ck($whPartial['components']['outbound_cop'] === null && $whPartial['components']['CM_kept_cop'] === null);
ck(in_array('logistics_outbound_unknown', $whPartial['missing_codes'], true));
// Unknown warehouse label falls back to the default bundle wholesale.
$whDefault = Profit::evaluate(product(['warehouse' => 'Bodega sur']), $whCfg, ASOF)['base'];
ck($whDefault['components']['outbound_cop'] === 12000);
echo "warehouse override PASS\n";

// --- fail-closed acquisition ---------------------------------------------------------
$noDeclared = product();
unset($noDeclared['declared_acquisition_cop']);
$noAcq = Profit::evaluate($noDeclared, $cfg, ASOF)['base'];
ck($noAcq['status'] === 'insufficient_cost_data');
ck(in_array('acquisition_cost_unknown', $noAcq['missing_codes'], true));
ck($noAcq['components']['acquisition_unit_cop'] === null);
ck($noAcq['components']['platform_fee_cop'] === null && $noAcq['components']['acquisition_cop'] === null);
ck($noAcq['components']['CM_kept_cop'] === null);
ck($noAcq['E_CM_ship_cop'] === null && $noAcq['CAC_max_cop'] === null && $noAcq['r_star_bps'] === null);
// Loss_RTO does not depend on acquisition and stays honestly computable.
ck($noAcq['components']['Loss_RTO_cop'] === 30500);

// Mode unknown: declared unit is shown, but no acquisition total is emitted.
$unknownModeCfg = fullConfig();
$unknownModeCfg['acquisition']['mode'] = 'unknown';
$unknownMode = Profit::evaluate(product(), $unknownModeCfg, ASOF)['base'];
ck($unknownMode['components']['acquisition_unit_cop'] === 60000);
ck($unknownMode['components']['platform_fee_cop'] === null && $unknownMode['components']['acquisition_cop'] === null);
ck(in_array('acquisition_cost_unknown', $unknownMode['missing_codes'], true));

// Platform fee not declared -> explicit zero required, never inferred.
$noFeeCfg = fullConfig();
$noFeeCfg['acquisition']['platform_fee_pct_bps'] = null;
$noFee = Profit::evaluate(product(), $noFeeCfg, ASOF)['base'];
ck(in_array('platform_fee_unknown', $noFee['missing_codes'], true));
ck($noFee['components']['acquisition_cop'] === null && $noFee['components']['CM_kept_cop'] === null);

// Config map by identity and by external_id; row field wins over map.
$mapCfg = fullConfig(['acquisition_unit_costs_cop' => ['id-1' => 40000, '96' => 30000]]);
$mapRow = product();
unset($mapRow['declared_acquisition_cop']);
$fromMap = Profit::evaluate($mapRow, $mapCfg, ASOF)['base'];
// fee = bps(40000,250)=1000 + 1000 = 2000; C_acq = 42000.
ck($fromMap['components']['acquisition_unit_cop'] === 40000 && $fromMap['components']['acquisition_cop'] === 42000);
$fromExt = Profit::evaluate($mapRow, fullConfig(['acquisition_unit_costs_cop' => ['96' => 30000]]), ASOF)['base'];
ck($fromExt['components']['acquisition_unit_cop'] === 30000);
$numericPrefix = product(['external_id' => '1.5']);
unset($numericPrefix['declared_acquisition_cop']);
$numericPrefixResult = Profit::evaluate($numericPrefix, fullConfig(['acquisition_unit_costs_cop' => [1 => 30000]]), ASOF)['base'];
ck($numericPrefixResult['components']['acquisition_unit_cop'] === null, 'decimal external IDs never coerce to an integer cost-map key');
ck(in_array('acquisition_cost_unknown', $numericPrefixResult['missing_codes'], true), 'coerced numeric IDs fail closed as unknown acquisition');
$explicitNullRow = product(['declared_acquisition_cop' => null]);
$explicitNull = Profit::evaluate($explicitNullRow, $mapCfg, ASOF)['base'];
ck($explicitNull['components']['acquisition_unit_cop'] === null);
ck(in_array('acquisition_cost_unknown', $explicitNull['missing_codes'], true));

// Malformed declared values fail closed with their own code.
foreach ([-1, 60000.0, 'abc', true, 10000000001] as $badValue) {
    $bad = Profit::evaluate(product(['declared_acquisition_cop' => $badValue]), $cfg, ASOF)['base'];
    ck($bad['status'] === 'insufficient_cost_data');
    ck(in_array('declared_acquisition_invalid', $bad['missing_codes'], true));
    ck($bad['components']['acquisition_cop'] === null && $bad['E_CM_ship_cop'] === null);
}
echo "acquisition fail-closed PASS\n";

// --- other missing components ---------------------------------------------------------
$noRecoveryCfg = fullConfig();
$noRecoveryCfg['scenarios']['base']['recovery_pct_bps'] = null;
$noRec = Profit::evaluate(product(), $noRecoveryCfg, ASOF)['base'];
ck($noRec['components']['recovery_value_cop'] === null && $noRec['components']['Loss_postdel_cop'] === null);
ck(in_array('recovery_pct_unknown', $noRec['missing_codes'], true));
// CM itself does not need recovery.
ck($noRec['components']['CM_kept_cop'] === 9000 && $noRec['E_CM_ship_cop'] === null);

$noCacCfg = fullConfig();
$noCacCfg['scenarios']['base']['cac_cop_per_dispatched'] = null;
$noCac = Profit::evaluate(product(), $noCacCfg, ASOF)['base'];
ck(in_array('scenario_cac_unknown', $noCac['missing_codes'], true));
ck($noCac['components']['CM_kept_cop'] === null && $noCac['components']['Loss_RTO_cop'] === null);
ck($noCac['components']['Loss_postdel_cop'] === 61500);

$noPrice = Profit::evaluate(product(['display_price' => null]), $cfg, ASOF)['base'];
ck(in_array('display_price_missing_or_invalid', $noPrice['missing_codes'], true));
ck($noPrice['components']['display_price_cop'] === null && $noPrice['components']['CM_kept_cop'] === null);
ck($noPrice['components']['outbound_cop'] === 12000 && $noPrice['components']['Loss_RTO_cop'] === 30500);
$zeroPrice = Profit::evaluate(product(['display_price' => 0]), $cfg, ASOF)['base'];
ck(in_array('display_price_missing_or_invalid', $zeroPrice['missing_codes'], true));

// Invalid config: nothing computed, config_version null, single fatal code.
$badCfgOut = Profit::evaluate(product(), ['bogus' => 1], ASOF);
ck(array_keys($badCfgOut) === ['conservative', 'base', 'favorable']);
foreach ($badCfgOut as $scenarioOut) {
    ck($scenarioOut['status'] === 'insufficient_cost_data');
    ck($scenarioOut['missing_codes'] === ['config_invalid']);
    ck($scenarioOut['config_version'] === null);
    ck($scenarioOut['components']['acquisition_cop'] === null && $scenarioOut['E_CM_ship_cop'] === null);
}
echo "missing components PASS\n";

// --- refusal sweep ------------------------------------------------------------------------
/*
 * Base A=5475, LossRTO=30500: E(r) = (1-r)*5475 - r*30500.
 * r=0:5475; 1000:1877.5->1878; 2000:-1720; 3000:-5317.5->-5318; 5000:-12512.5->-12513.
 * Bracket 1000..2000: 1000 + round(1000*1878/3598) = 1000+522 = 1522 (= r_star).
 */
$sweep = Profit::sweepRefusal(product(), $cfg['scenarios']['base'], [0, 1000, 2000, 3000, 5000], $cfg);
ck(array_column($sweep['points'], 'r_bps') === [0, 1000, 2000, 3000, 5000]);
ck(array_column($sweep['points'], 'E_CM_ship_cop') === [5475, 1878, -1720, -5318, -12513]);
ck($sweep['points'][0]['E_CM_ship'] === 5475);
ck($sweep['break_even_r_bps'] === 1522 && $sweep['break_even_kind'] === 'interpolated');
$prev = null;
foreach ($sweep['points'] as $point) {
    if ($prev !== null) {
        ck($point['E_CM_ship_cop'] <= $prev);
    }
    $prev = $point['E_CM_ship_cop'];
}

// Unsorted/duplicated/invalid grid entries normalize deterministically.
$sweepShuffled = Profit::sweepRefusal(product(), $cfg['scenarios']['base'], [5000, 0, 2000, 2000, -5, 10001, 'x'], $cfg);
ck(array_column($sweepShuffled['points'], 'r_bps') === [0, 2000, 5000]);

// No crossing inside the grid.
$above = Profit::sweepRefusal(product(), $cfg['scenarios']['base'], [0, 1000], $cfg);
ck($above['break_even_r_bps'] === null && $above['break_even_kind'] === 'above_grid');
$below = Profit::sweepRefusal(product(), $cfg['scenarios']['base'], [3000, 5000], $cfg);
ck($below['break_even_r_bps'] === null && $below['break_even_kind'] === 'below_grid');

// Exact break-even: zero platform fee, unit 63875, q=0, cac 5000.
// CM = 100000-63875-12000-8000-2000-5000-1500 = 7625; LossRTO=30500.
// E(2000) = 0.8*7625 - 0.2*30500 = 0 exactly.
$exactCfg = fullConfig([
    'acquisition' => ['mode' => 'sale_price_payable', 'platform_fee_pct_bps' => 0, 'platform_fee_fixed_cop' => 0],
]);
$exactScenario = ['refusal_bps' => null, 'return_bps' => 0, 'cac_cop_per_dispatched' => 5000, 'recovery_pct_bps' => 5000];
$exact = Profit::sweepRefusal(product(['declared_acquisition_cop' => 63875]), $exactScenario, [1000, 2000, 3000], $exactCfg);
ck(array_column($exact['points'], 'E_CM_ship_cop') === [3813, 0, -3813]);
ck($exact['break_even_r_bps'] === 2000 && $exact['break_even_kind'] === 'exact');

// Without the full config (or with a bad scenario) every point is null.
$noCfgSweep = Profit::sweepRefusal(product(), $cfg['scenarios']['base'], [0, 2000]);
ck(array_column($noCfgSweep['points'], 'E_CM_ship_cop') === [null, null]);
ck($noCfgSweep['break_even_kind'] === 'insufficient_cost_data');
$badScenarioSweep = Profit::sweepRefusal(product(), ['refusal_bps' => 1], [0], $cfg);
ck($badScenarioSweep['points'][0]['E_CM_ship_cop'] === null);
echo "refusal sweep PASS\n";

// --- config validation mutations (fail-closed) ---------------------------------------------
$validShuffled = [
    'provisional' => false,
    'gateway' => null,
    'prepaid_mix_bps' => 0,
    'scenarios' => [
        'favorable' => ['recovery_pct_bps' => 6000, 'cac_cop_per_dispatched' => 3000, 'return_bps' => 200, 'refusal_bps' => 1500],
        'base' => ['cac_cop_per_dispatched' => 5000, 'refusal_bps' => 2000, 'recovery_pct_bps' => 5000, 'return_bps' => 500],
        'conservative' => ['return_bps' => 1000, 'recovery_pct_bps' => 5000, 'refusal_bps' => 3000, 'cac_cop_per_dispatched' => 8000],
    ],
    'handling' => ['handling_cop' => 1500, 'packaging_cop' => 2000],
    'logistics' => [
        'by_warehouse' => [],
        'default' => ['insurance_cop' => 2000, 'cod_pct_bps' => 300, 'cod_fixed_cop' => 3000, 'return_freight_cop' => 10000, 'outbound_cop' => 12000],
    ],
    'acquisition_unit_costs_cop' => [],
    'acquisition' => ['platform_fee_fixed_cop' => 1000, 'mode' => 'sale_price_payable', 'platform_fee_pct_bps' => 250],
    'config_version' => 'profitability-1.0.0',
    'schema' => Profit::SCHEMA,
];
ck(Profit::validateConfig($validShuffled) === $cfg);
ck(Profit::configSha256($validShuffled) === Profit::configSha256($cfg));
ck(preg_match('/\A[a-f0-9]{64}\z/D', Profit::configSha256($cfg)) === 1);
// Determinism: identical inputs -> identical outputs.
ck(Profit::evaluate(product(), $cfg, ASOF) === Profit::evaluate(product(), $cfg, ASOF));

$invalids = [];
$b = $cfg; $b['extra'] = 1; $invalids[] = $b;
$b = $cfg; unset($b['gateway']); $invalids[] = $b;
$b = $cfg; $b['schema'] = 'other'; $invalids[] = $b;
$b = $cfg; $b['config_version'] = 'profitability-1.0'; $invalids[] = $b;
$b = $cfg; $b['config_version'] = 100; $invalids[] = $b;
$b = $cfg; $b['provisional'] = 'false'; $invalids[] = $b;
$b = $cfg; $b['acquisition']['mode'] = 'guess'; $invalids[] = $b;
$b = $cfg; $b['acquisition']['platform_fee_pct_bps'] = 10001; $invalids[] = $b;
$b = $cfg; $b['acquisition']['platform_fee_pct_bps'] = -1; $invalids[] = $b;
$b = $cfg; $b['acquisition']['platform_fee_pct_bps'] = 250.0; $invalids[] = $b;
$b = $cfg; $b['acquisition']['platform_fee_fixed_cop'] = '1000'; $invalids[] = $b;
$b = $cfg; $b['acquisition']['platform_fee_fixed_cop'] = 10000000001; $invalids[] = $b;
$b = $cfg; $b['acquisition_unit_costs_cop'] = ['id-1' => -5]; $invalids[] = $b;
$b = $cfg; $b['acquisition_unit_costs_cop'] = ['id-1' => 5.0]; $invalids[] = $b;
$b = $cfg; unset($b['logistics']['default']['insurance_cop']); $invalids[] = $b;
$b = $cfg; $b['logistics']['default']['extra'] = 1; $invalids[] = $b;
$b = $cfg; $b['logistics']['default']['cod_pct_bps'] = 10001; $invalids[] = $b;
$b = $cfg; $b['logistics']['by_warehouse'] = ['' => $b['logistics']['default']]; $invalids[] = $b;
$b = $cfg; $b['logistics']['by_warehouse'] = [123 => $b['logistics']['default']]; $invalids[] = $b;
$b = $cfg; $b['logistics']['by_warehouse'] = [' Bodega ' => $b['logistics']['default']]; $invalids[] = $b;
$b = $cfg; $b['handling']['packaging_cop'] = 2000.0; $invalids[] = $b;
$b = $cfg; unset($b['scenarios']['favorable']); $invalids[] = $b;
$b = $cfg; $b['scenarios']['optimistic'] = $b['scenarios']['base']; $invalids[] = $b;
$b = $cfg; $b['scenarios']['base']['refusal_bps'] = 10001; $invalids[] = $b;
$b = $cfg; $b['scenarios']['base']['return_bps'] = -1; $invalids[] = $b;
$b = $cfg; $b['scenarios']['base']['cac_cop_per_dispatched'] = 10000000001; $invalids[] = $b;
$b = $cfg; $b['scenarios']['base']['recovery_pct_bps'] = 5000.0; $invalids[] = $b;
$b = $cfg; unset($b['scenarios']['base']['recovery_pct_bps']); $invalids[] = $b;
$b = $cfg; $b['prepaid_mix_bps'] = 10001; $invalids[] = $b;
$b = $cfg; $b['gateway'] = ['pct_bps' => 299]; $invalids[] = $b;
$b = $cfg; $b['gateway'] = ['pct_bps' => 299.0, 'fixed_cop' => 900]; $invalids[] = $b;
$b = $cfg; $b['gateway'] = 'none'; $invalids[] = $b;
foreach ($invalids as $invalid) {
    ck(Profit::validateConfig($invalid) === null);
}
ck(Profit::validateConfig(null) === null && Profit::validateConfig('x') === null && Profit::validateConfig(42) === null);
echo "config validation PASS (" . count($invalids) . " invalid mutations)\n";

echo "Commercial profitability PASS (" . $GLOBALS['ck_count'] . " assertions)\n";

<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * Pure stage-2 commercial profitability descriptors (no persistence, no UI,
 * no wiring, no clock/network: the caller supplies $asOf and a validated
 * operator-declared config).
 *
 * Methodology authority: INTELLIGENCE-PRODUCT-SELECTION-METHODOLOGY.md §3.
 * Inputs are stage-1 normalized rows as produced by
 * CommercialPrequalification::normalize() (identity, external_id, sku,
 * store, title, display_price, suggested_price, display_stock, categories,
 * warehouse, observed_ts). A stage-1 evaluate() record alone is NOT enough
 * (it carries no prices/stock); callers must merge record + normalized row.
 *
 * Money is INT COP pesos. Percentages are INT basis points (250 = 2.50%),
 * never floats. There is no float arithmetic anywhere in this engine.
 *
 * --- Rounding (exact definition) -------------------------------------------
 * bpsAmount(amount, bps) = divRoundHalfUp(amount * bps, 10000).
 * divRoundHalfUp(n, d>0) rounds n/d to the nearest integer, ties away from
 * zero (n = -5000, d = 10000 -> -1). Every bps multiplication and every
 * expected-value division uses this single rule; no other rounding exists.
 *
 * --- Acquisition (fail-closed, the critical rule) ---------------------------
 * Stored fields never contain acquisition cost, and the suggested-display
 * spread is positioning, NOT margin: suggested_price is accepted in the
 * input row but is never read by the computation. C_acq is computable only
 * when ALL of the following hold:
 *   1. config acquisition.mode === 'sale_price_payable'
 *      (the operator declares the unit cost is the sale price payable);
 *   2. a declared unit cost exists: the row extension field
 *      'declared_acquisition_cop' if the key is present on the row
 *      (an explicit null there overrides the config map), otherwise the
 *      config map 'acquisition_unit_costs_cop' looked up by identity,
 *      then by external_id;
 *   3. both platform fee fields are declared (pct_bps and fixed cop;
 *      a genuine zero fee must be declared as 0, never inferred).
 * Then C_acq = unit + bpsAmount(unit, platform_fee_pct_bps) + fixed.
 * Otherwise acquisition_cop is null, the top-level contribution outputs
 * (E_CM_ship_cop, CAC_max_cop, r_star_bps) are null, and missing_codes
 * carries 'acquisition_cost_unknown' (mode unknown or unit absent),
 * 'declared_acquisition_invalid' (present but malformed/out of range),
 * and/or 'platform_fee_unknown'. Nothing is ever fabricated.
 *
 * --- Logistics / handling ----------------------------------------------------
 * 'logistics.default' is the default bundle. 'logistics.by_warehouse' maps
 * an exact warehouse label to a whole bundle override: when the product
 * warehouse matches a label, that bundle REPLACEs the default wholesale
 * (null fields inside the override are missing, never filled per-field
 * from the default). Bundle keys, all ?int: outbound_cop,
 * return_freight_cop, cod_fixed_cop, cod_pct_bps, insurance_cop.
 * cod_fee_cop (full COD tariff for one COD kept order) =
 * cod_fixed + bpsAmount(P, cod_pct_bps) + insurance_cop.
 *
 * Prepaid/gateway decomposition (resolved ambiguity): the methodology
 * formula subtracts both F_cod and F_gw from a kept order, but really each
 * kept order pays only one of them, so the engine computes the mix-weighted
 * EXPECTED components per kept order:
 *   gateway_fee_cop        = bpsAmount(gateway_tariff, prepaid_mix_bps)
 *   cod_fee_expected_cop   = bpsAmount(cod_fee_cop, 10000 - prepaid_mix_bps)
 *   collection_fee_expected_cop = the sum of those two rounded components.
 *   CM_kept subtracts collection_fee_expected_cop only (never both tariffs
 *   in full). COD-only cases: prepaid_mix_bps === 0, or prepaid_mix_bps
 *   === null with gateway === null (null gateway = no prepaid declared),
 *   give gateway_fee_cop = 0 with flag 'gateway_zero_cod_only' and
 *   cod_fee_expected_cop = cod_fee_cop. For prepaid_mix_bps > 0 a missing
 *   gateway tariff yields 'gateway_fee_unknown'; a null mix with a declared
 *   gateway yields 'prepaid_mix_unknown'.
 *
 * --- Formulas (per scenario, integer pipeline) -------------------------------
 * P = display_price (the amount paid at the door; it already embeds the
 * plan increment, which is therefore never counted again).
 *   recovery_value_cop = bpsAmount(P, recovery_pct_bps)   (scenario field)
 *   CM_kept            = P - C_acq - F_out - collection_expected
 *                          - K_pack - CAC_d - K_handle
 *   Loss_RTO           = F_out + F_ret + K_pack + CAC_d + K_handle
 *   Loss_postdel       = P - recovery_value + F_ret + K_handle
 *                        (return handling once; packaging is not re-charged)
 *   A                  = divRoundHalfUp((10000-q)*CM_kept - q*Loss_postdel, 10000)
 *   E[CM_ship]         = divRoundHalfUp((10000-r)*A - r*Loss_RTO, 10000)
 * where r = refusal_bps, q = return_bps (post-delivery, per delivered).
 * A is rounded first (it is the expected value per delivered order), then
 * E is rounded: exactly two rounding steps, documented so hand checks
 * reproduce byte-for-byte.
 *
 * CAC_max (resolved ambiguity): §3 says "E[CM_ship] solved with CAC_d = 0".
 * Taken literally E at CAC=0 is not itself a break-even CAC, because CAC
 * also sits inside Loss_RTO. Solving E(CAC)=0 properly:
 *   E(CAC) = E0 - CAC * [(1-r)(1-q) + r],  CAC_max = E0 / [(1-r)(1-q)+r]
 * with E0 = E at CAC=0 (also exposed as component
 * 'expected_cm_at_zero_cac_cop'). The coefficient is computed exactly as
 * ((10000-r)(10000-q) + r*10000) / 10^8 with gcd reduction. CAC_max may be
 * negative (even CAC=0 loses money); flag 'cac_max_nonpositive' records it.
 *
 * r_star (resolved ambiguity): §3's simplified r* = CM_kept/(CM_kept +
 * Loss_RTO) is the q=0 special case. The primary r_star_bps solves the full
 * E(r)=0: r = A/(A + Loss_RTO), rounded to bps (signed; negative means no
 * feasible refusal rate). The simplified value is kept as component
 * 'r_star_simplified_bps'. Denominator <= 0 -> null + flag.
 *
 * Effective CAC per kept = CAC_d / [(1-r)(1-q)], exact integer scaling
 * (null + flag when (1-r)(1-q) = 0).
 *
 * Top-level E_CM_ship_cop / CAC_max_cop / r_star_bps are non-null only when
 * status === 'computed'. Components are individually int|null and show
 * whatever is honestly computable from declared inputs (e.g. Loss_RTO does
 * not depend on acquisition cost), but contribution outputs never appear
 * unless every needed component is present.
 *
 * --- Config validation ---------------------------------------------------------
 * validateConfig() is fail-closed (null on any violation) with exact keys
 * at every level. Cost fields are ?int: null means "not declared" (valid
 * skeleton, computes nothing) and validateConfig(defaultConfig()) ===
 * defaultConfig(). Ranges: bps 0..10000, money 0..10_000_000_000, ints
 * only (floats/numeric strings/bools rejected). Scenarios must carry
 * exactly conservative/base/favorable, each with refusal_bps, return_bps,
 * cac_cop_per_dispatched, recovery_pct_bps (all ?int; recovery_pct_bps is
 * a scenario field — resolved ambiguity, the spec names no other home).
 * defaultConfig() invents NO rates: every cost/scenario field is null,
 * acquisition mode 'unknown', provisional true: "operator must declare".
 *
 * --- Output shape (per product per scenario) -----------------------------------
 * [
 *   'identity' => string, 'scenario' => string,
 *   'status' => 'computed'|'insufficient_cost_data',
 *   'components' => [display_price_cop, acquisition_unit_cop,
 *     platform_fee_cop, acquisition_cop, outbound_cop, return_freight_cop,
 *     insurance_cop, cod_fee_cop, gateway_tariff_cop, gateway_fee_cop,
 *     cod_fee_expected_cop, collection_fee_expected_cop, packaging_cop,
 *     handling_cop, recovery_value_cop, refund_cop, CM_kept_cop,
 *     Loss_RTO_cop, Loss_postdel_cop, expected_cm_ship_cop,
 *     expected_cm_at_zero_cac_cop, cac_per_kept_cop,
 *     r_star_simplified_bps]  (each ?int),
 *   'missing_codes' => list<string> (deterministic order, see class code),
 *   'flags' => list<string>,
 *   'E_CM_ship_cop' => ?int, 'CAC_max_cop' => ?int, 'r_star_bps' => ?int,
 *   'cac_per_kept_cop' => ?int (mirrors the component; scenario-rate only,
 *     so it can be int even when status is insufficient for other costs),
 *   'config_version' => ?string (null when the config is invalid),
 *   'evaluated_at' => int ($asOf),
 * ]
 * evaluate() returns these keyed by scenario (conservative, base,
 * favorable). evaluateBatch() flattens product-major. There is NO blended
 * score: scenarios are reported side by side, never averaged.
 *
 * sweepRefusal(product, scenarioConfig, gridBps, config): the spec's
 * three-argument form cannot compute anything without the full declared
 * config (logistics/acquisition live outside a scenario), so the full
 * config is an optional 4th argument; without it every point is null.
 * scenarioConfig is one scenario shape; each grid point overrides its
 * refusal_bps. Returns ['points' => [['r_bps'=>int,
 * 'E_CM_ship_cop'=>?int,'E_CM_ship'=>?int alias], ...] (grid normalized to
 * valid unique bps ascending), 'break_even_r_bps' => ?int,
 * 'break_even_kind' => 'exact'|'interpolated'|'above_grid'|'below_grid'|
 * 'insufficient_cost_data'|'no_crossing']. Interpolation is integer linear
 * between the bracketing points.
 */
final class CommercialProfitability
{
    public const SCHEMA = 'bakata-commercial-profitability-v1';
    public const SCENARIOS = ['conservative', 'base', 'favorable'];
    public const MAX_MONEY_COP = 10000000000;

    private const COMPONENT_KEYS = [
        'display_price_cop', 'acquisition_unit_cop', 'platform_fee_cop',
        'acquisition_cop', 'outbound_cop', 'return_freight_cop',
        'insurance_cop', 'cod_fee_cop', 'gateway_tariff_cop',
        'gateway_fee_cop', 'cod_fee_expected_cop',
        'collection_fee_expected_cop', 'packaging_cop', 'handling_cop',
        'recovery_value_cop', 'refund_cop', 'CM_kept_cop', 'Loss_RTO_cop',
        'Loss_postdel_cop', 'expected_cm_ship_cop',
        'expected_cm_at_zero_cac_cop', 'cac_per_kept_cop',
        'r_star_simplified_bps',
    ];

    private const LOGISTICS_BUNDLE_KEYS = [
        'outbound_cop', 'return_freight_cop', 'cod_fixed_cop',
        'cod_pct_bps', 'insurance_cop',
    ];

    private const SCENARIO_KEYS = [
        'refusal_bps', 'return_bps', 'cac_cop_per_dispatched',
        'recovery_pct_bps',
    ];

    /** Skeleton only: every cost null, mode unknown, provisional. */
    public static function defaultConfig(): array
    {
        $blankBundle = [
            'outbound_cop' => null,
            'return_freight_cop' => null,
            'cod_fixed_cop' => null,
            'cod_pct_bps' => null,
            'insurance_cop' => null,
        ];
        $blankScenario = [
            'refusal_bps' => null,
            'return_bps' => null,
            'cac_cop_per_dispatched' => null,
            'recovery_pct_bps' => null,
        ];
        return [
            'schema' => self::SCHEMA,
            'config_version' => 'profitability-1.0.0',
            'acquisition' => [
                'mode' => 'unknown',
                // Basis points int (250 = 2.50%). Resolved ambiguity: the
                // spec's 'platform_fee_pct' is stored as *_bps everywhere.
                'platform_fee_pct_bps' => null,
                'platform_fee_fixed_cop' => null,
            ],
            'acquisition_unit_costs_cop' => [],
            'logistics' => [
                'default' => $blankBundle,
                'by_warehouse' => [],
            ],
            'handling' => [
                'packaging_cop' => null,
                'handling_cop' => null,
            ],
            'scenarios' => [
                'conservative' => $blankScenario,
                'base' => $blankScenario,
                'favorable' => $blankScenario,
            ],
            'prepaid_mix_bps' => null,
            'gateway' => null,
            'provisional' => true,
        ];
    }

    /** Fail-closed: exact keys and sane ranges, or null. Canonical order. */
    public static function validateConfig(mixed $config): ?array
    {
        if (!is_array($config)
            || !self::exactKeys($config, ['schema', 'config_version', 'acquisition', 'acquisition_unit_costs_cop', 'logistics', 'handling', 'scenarios', 'prepaid_mix_bps', 'gateway', 'provisional'])
            || ($config['schema'] ?? null) !== self::SCHEMA
            || !is_string($config['config_version'] ?? null)
            || preg_match('/\Aprofitability-\d+\.\d+\.\d+\z/D', $config['config_version']) !== 1
            || !is_bool($config['provisional'] ?? null)
        ) {
            return null;
        }

        $acq = $config['acquisition'];
        if (!is_array($acq)
            || !self::exactKeys($acq, ['mode', 'platform_fee_pct_bps', 'platform_fee_fixed_cop'])
            || !in_array($acq['mode'] ?? null, ['sale_price_payable', 'unknown'], true)
            || !self::optBps($acq['platform_fee_pct_bps'])
            || !self::optMoney($acq['platform_fee_fixed_cop'])
        ) {
            return null;
        }

        $unitCosts = $config['acquisition_unit_costs_cop'];
        if (!is_array($unitCosts)) {
            return null;
        }
        $unitCostsOut = [];
        foreach ($unitCosts as $key => $value) {
            $keyStr = is_int($key) ? (string) $key : $key;
            if (!is_string($keyStr) || $keyStr === '' || !self::optMoney($value)) {
                return null;
            }
            $unitCostsOut[$keyStr] = $value;
        }
        ksort($unitCostsOut, SORT_STRING);

        $logistics = $config['logistics'];
        if (!is_array($logistics)
            || !self::exactKeys($logistics, ['default', 'by_warehouse'])
            || !is_array($logistics['by_warehouse'] ?? null)
        ) {
            return null;
        }
        $defaultBundle = self::validateBundle($logistics['default'] ?? null);
        if ($defaultBundle === null) {
            return null;
        }
        $byWarehouse = [];
        foreach ($logistics['by_warehouse'] as $label => $bundle) {
            if (!is_string($label) || $label === '' || $label !== trim($label)) {
                return null;
            }
            $validated = self::validateBundle($bundle);
            if ($validated === null) {
                return null;
            }
            $byWarehouse[$label] = $validated;
        }
        ksort($byWarehouse, SORT_STRING);

        $handling = $config['handling'];
        if (!is_array($handling)
            || !self::exactKeys($handling, ['packaging_cop', 'handling_cop'])
            || !self::optMoney($handling['packaging_cop'])
            || !self::optMoney($handling['handling_cop'])
        ) {
            return null;
        }

        $scenarios = $config['scenarios'];
        if (!is_array($scenarios)
            || !self::exactKeys($scenarios, self::SCENARIOS)
        ) {
            return null;
        }
        $scenariosOut = [];
        foreach (self::SCENARIOS as $name) {
            $validated = self::validateScenario($scenarios[$name]);
            if ($validated === null) {
                return null;
            }
            $scenariosOut[$name] = $validated;
        }

        $prepaidMix = $config['prepaid_mix_bps'];
        if (!self::optBps($prepaidMix)) {
            return null;
        }

        $gateway = $config['gateway'];
        $gatewayOut = null;
        if ($gateway !== null) {
            if (!is_array($gateway)
                || !self::exactKeys($gateway, ['pct_bps', 'fixed_cop'])
                || !self::optBps($gateway['pct_bps'])
                || !self::optMoney($gateway['fixed_cop'])
            ) {
                return null;
            }
            $gatewayOut = [
                'pct_bps' => $gateway['pct_bps'],
                'fixed_cop' => $gateway['fixed_cop'],
            ];
        }

        return [
            'schema' => self::SCHEMA,
            'config_version' => $config['config_version'],
            'acquisition' => [
                'mode' => $acq['mode'],
                'platform_fee_pct_bps' => $acq['platform_fee_pct_bps'],
                'platform_fee_fixed_cop' => $acq['platform_fee_fixed_cop'],
            ],
            'acquisition_unit_costs_cop' => $unitCostsOut,
            'logistics' => [
                'default' => $defaultBundle,
                'by_warehouse' => $byWarehouse,
            ],
            'handling' => [
                'packaging_cop' => $handling['packaging_cop'],
                'handling_cop' => $handling['handling_cop'],
            ],
            'scenarios' => $scenariosOut,
            'prepaid_mix_bps' => $prepaidMix,
            'gateway' => $gatewayOut,
            'provisional' => $config['provisional'],
        ];
    }

    public static function configSha256(array $config): string
    {
        return hash('sha256', self::canonicalJson($config));
    }

    /**
     * Integer bps amount, half-up (ties away from zero):
     * divRoundHalfUp(amount * bps, 10000). $bps must be 0..10000 and
     * |$amount| must keep the product inside int64.
     */
    public static function bpsAmount(int $amountCop, int $bps): int
    {
        if ($bps < 0 || $bps > 10000) {
            throw new \InvalidArgumentException('bps out of range 0..10000');
        }
        if ($amountCop > 900000000000000 || $amountCop < -900000000000000) {
            throw new \InvalidArgumentException('amount out of safe int64 range for bps multiplication');
        }
        return self::divRoundHalfUp($amountCop * $bps, 10000);
    }

    /** Nearest integer of n/d (d > 0), ties away from zero. */
    public static function divRoundHalfUp(int $numerator, int $denominator): int
    {
        if ($denominator <= 0) {
            throw new \InvalidArgumentException('denominator must be positive');
        }
        $sign = $numerator < 0 ? -1 : 1;
        $abs = $numerator < 0 ? -$numerator : $numerator;
        $quotient = intdiv($abs, $denominator);
        $remainder = $abs % $denominator;
        if (2 * $remainder >= $denominator) {
            ++$quotient;
        }
        return $sign * $quotient;
    }

    /**
     * All three scenario outputs for one product, keyed in SCENARIOS order.
     * An invalid config fails closed per scenario (never falls back to
     * defaults: there are no default rates to fall back to).
     */
    public static function evaluate(array $product, mixed $config, int $asOf): array
    {
        $cfg = self::validateConfig($config);
        $out = [];
        foreach (self::SCENARIOS as $scenario) {
            $out[$scenario] = self::computeCore(
                $product,
                $cfg,
                $cfg !== null ? $cfg['scenarios'][$scenario] : null,
                $scenario,
                $asOf,
                null,
                $cfg === null ? 'config_invalid' : null
            );
        }
        return $out;
    }

    /** One scenario output; an unknown scenario name fails closed. */
    public static function evaluateScenario(array $product, string $scenario, mixed $config, int $asOf): array
    {
        $cfg = self::validateConfig($config);
        if ($cfg === null) {
            return self::computeCore($product, null, null, $scenario, $asOf, null, 'config_invalid');
        }
        if (!in_array($scenario, self::SCENARIOS, true)) {
            return self::computeCore($product, $cfg, null, $scenario, $asOf, null, 'scenario_unknown');
        }
        return self::computeCore($product, $cfg, $cfg['scenarios'][$scenario], $scenario, $asOf, null, null);
    }

    /** Flat list: input product order major, scenario order minor. */
    public static function evaluateBatch(array $products, mixed $config, int $asOf): array
    {
        $cfg = self::validateConfig($config);
        $out = [];
        foreach ($products as $product) {
            if (!is_array($product)) {
                continue;
            }
            foreach (self::SCENARIOS as $scenario) {
                $out[] = self::computeCore(
                    $product,
                    $cfg,
                    $cfg !== null ? $cfg['scenarios'][$scenario] : null,
                    $scenario,
                    $asOf,
                    null,
                    $cfg === null ? 'config_invalid' : null
                );
            }
        }
        return $out;
    }

    /**
     * Refusal sweep: E[CM_ship] per grid refusal rate for one scenario
     * shape (its refusal_bps is overridden per point). See docblock for
     * the return shape and the optional 4th argument rationale.
     */
    public static function sweepRefusal(array $product, mixed $scenarioConfig, array $gridBps, mixed $config = null): array
    {
        $cfg = self::validateConfig($config);
        $scenario = self::validateScenario($scenarioConfig);
        $grid = [];
        foreach ($gridBps as $entry) {
            if (is_int($entry) && $entry >= 0 && $entry <= 10000) {
                $grid[$entry] = true;
            }
        }
        $grid = array_keys($grid);
        sort($grid, SORT_NUMERIC);

        $points = [];
        foreach ($grid as $rBps) {
            if ($cfg === null || $scenario === null) {
                $points[] = ['r_bps' => $rBps, 'E_CM_ship_cop' => null, 'E_CM_ship' => null];
                continue;
            }
            $out = self::computeCore($product, $cfg, $scenario, 'sweep', 0, $rBps, null);
            $e = $out['components']['expected_cm_ship_cop'];
            $points[] = ['r_bps' => $rBps, 'E_CM_ship_cop' => $e, 'E_CM_ship' => $e];
        }

        $breakEven = null;
        $kind = 'no_crossing';
        $anyNull = false;
        $exact = null;
        foreach ($points as $point) {
            if ($point['E_CM_ship_cop'] === null) {
                $anyNull = true;
            } elseif ($point['E_CM_ship_cop'] === 0 && $exact === null) {
                $exact = $point['r_bps'];
            }
        }
        if ($exact !== null) {
            $breakEven = $exact;
            $kind = 'exact';
        } elseif ($anyNull || $points === []) {
            $kind = 'insufficient_cost_data';
        } else {
            $allPositive = true;
            $allNegative = true;
            foreach ($points as $point) {
                if ($point['E_CM_ship_cop'] <= 0) {
                    $allPositive = false;
                }
                if ($point['E_CM_ship_cop'] >= 0) {
                    $allNegative = false;
                }
            }
            if ($allPositive) {
                $kind = 'above_grid';
            } elseif ($allNegative) {
                $kind = 'below_grid';
            } else {
                for ($i = 1, $n = count($points); $i < $n; ++$i) {
                    $lo = $points[$i - 1];
                    $hi = $points[$i];
                    if ($lo['E_CM_ship_cop'] > 0 && $hi['E_CM_ship_cop'] < 0) {
                        $span = $hi['r_bps'] - $lo['r_bps'];
                        $drop = $lo['E_CM_ship_cop'] - $hi['E_CM_ship_cop'];
                        $breakEven = $lo['r_bps'] + self::divRoundHalfUp($span * $lo['E_CM_ship_cop'], $drop);
                        $kind = 'interpolated';
                        break;
                    }
                }
            }
        }

        return [
            'points' => $points,
            'break_even_r_bps' => $breakEven,
            'break_even_kind' => $kind,
        ];
    }

    // --- core -----------------------------------------------------------------

    private static function computeCore(
        array $product,
        ?array $cfg,
        ?array $scenario,
        string $scenarioName,
        int $asOf,
        ?int $overrideRefusalBps,
        ?string $fatalCode
    ): array {
        $components = array_fill_keys(self::COMPONENT_KEYS, null);
        $norm = self::parseProduct($product);

        if ($fatalCode !== null || $cfg === null || $scenario === null) {
            $code = $fatalCode ?? 'config_invalid';
            if ($cfg !== null && $scenario === null && $fatalCode === null) {
                $code = 'scenario_unknown';
            }
            return [
                'identity' => $norm['identity'],
                'scenario' => $scenarioName,
                'status' => 'insufficient_cost_data',
                'components' => $components,
                'missing_codes' => [$code],
                'flags' => [],
                'E_CM_ship_cop' => null,
                'CAC_max_cop' => null,
                'r_star_bps' => null,
                'cac_per_kept_cop' => null,
                'config_version' => $cfg['config_version'] ?? null,
                'evaluated_at' => $asOf,
            ];
        }

        $missing = [];
        $flags = [];
        $addMissing = static function (string $code) use (&$missing): void {
            if (!in_array($code, $missing, true)) {
                $missing[] = $code;
            }
        };

        // P: display_price only. suggested_price is never read.
        $price = $norm['display_price'];
        $p = ($price !== null && $price > 0 && $price <= self::MAX_MONEY_COP) ? $price : null;
        if ($p === null) {
            $addMissing('display_price_missing_or_invalid');
        }
        $components['display_price_cop'] = $p;
        $components['refund_cop'] = $p;

        // Acquisition.
        [$unit, $unitPresent, $unitMalformed] = self::declaredUnit($product, $norm, $cfg);
        if ($unit !== null) {
            $components['acquisition_unit_cop'] = $unit;
        }
        $acqCfg = $cfg['acquisition'];
        $modeSale = $acqCfg['mode'] === 'sale_price_payable';
        $feePctNull = $acqCfg['platform_fee_pct_bps'] === null;
        $feeFixedNull = $acqCfg['platform_fee_fixed_cop'] === null;
        if ($unitMalformed) {
            $addMissing('declared_acquisition_invalid');
        } elseif (!$modeSale || $unit === null) {
            $addMissing('acquisition_cost_unknown');
        }
        if ($modeSale && ($feePctNull || $feeFixedNull)) {
            $addMissing('platform_fee_unknown');
        }
        if ($modeSale && $unit !== null && !$feePctNull && !$feeFixedNull) {
            $platformFee = self::bpsAmount($unit, $acqCfg['platform_fee_pct_bps'])
                + $acqCfg['platform_fee_fixed_cop'];
            $components['platform_fee_cop'] = $platformFee;
            $components['acquisition_cop'] = $unit + $platformFee;
        }

        // Logistics bundle (warehouse override replaces wholesale).
        $bundle = $cfg['logistics']['default'];
        $warehouse = $norm['warehouse'];
        if ($warehouse !== null && isset($cfg['logistics']['by_warehouse'][$warehouse])) {
            $bundle = $cfg['logistics']['by_warehouse'][$warehouse];
        }
        $components['outbound_cop'] = $bundle['outbound_cop'];
        $components['return_freight_cop'] = $bundle['return_freight_cop'];
        $components['insurance_cop'] = $bundle['insurance_cop'];
        if ($bundle['outbound_cop'] === null) {
            $addMissing('logistics_outbound_unknown');
        }
        if ($bundle['return_freight_cop'] === null) {
            $addMissing('logistics_return_freight_unknown');
        }
        $codFieldsNull = $bundle['cod_fixed_cop'] === null
            || $bundle['cod_pct_bps'] === null
            || $bundle['insurance_cop'] === null;
        if ($codFieldsNull) {
            $addMissing('logistics_cod_unknown');
        }
        $codFee = null;
        if ($p !== null && !$codFieldsNull) {
            $codFee = $bundle['cod_fixed_cop']
                + self::bpsAmount($p, $bundle['cod_pct_bps'])
                + $bundle['insurance_cop'];
            $components['cod_fee_cop'] = $codFee;
        }

        // Gateway / prepaid decomposition.
        $gateway = $cfg['gateway'];
        $mix = $cfg['prepaid_mix_bps'];
        $gatewayTariff = null;
        if ($p !== null && $gateway !== null
            && $gateway['pct_bps'] !== null && $gateway['fixed_cop'] !== null
        ) {
            $gatewayTariff = self::bpsAmount($p, $gateway['pct_bps']) + $gateway['fixed_cop'];
            $components['gateway_tariff_cop'] = $gatewayTariff;
        }
        $codExpected = null;
        $gatewayExpected = null;
        if ($mix === 0 || ($mix === null && $gateway === null)) {
            $flags[] = 'gateway_zero_cod_only';
            $gatewayExpected = 0;
            $codExpected = $codFee;
        } elseif ($mix === null) {
            $addMissing('prepaid_mix_unknown');
        } else {
            // $mix > 0
            if ($gateway === null || $gateway['pct_bps'] === null || $gateway['fixed_cop'] === null) {
                $addMissing('gateway_fee_unknown');
            }
            if ($codFee !== null) {
                $codExpected = self::bpsAmount($codFee, 10000 - $mix);
            }
            if ($gatewayTariff !== null) {
                $gatewayExpected = self::bpsAmount($gatewayTariff, $mix);
            }
        }
        $components['gateway_fee_cop'] = $gatewayExpected;
        $components['cod_fee_expected_cop'] = $codExpected;
        if ($codExpected !== null && $gatewayExpected !== null) {
            $components['collection_fee_expected_cop'] = $codExpected + $gatewayExpected;
        }

        // Handling.
        $components['packaging_cop'] = $cfg['handling']['packaging_cop'];
        $components['handling_cop'] = $cfg['handling']['handling_cop'];
        if ($cfg['handling']['packaging_cop'] === null || $cfg['handling']['handling_cop'] === null) {
            $addMissing('handling_unknown');
        }

        // Scenario rates.
        $rBps = $overrideRefusalBps ?? $scenario['refusal_bps'];
        $qBps = $scenario['return_bps'];
        $cac = $scenario['cac_cop_per_dispatched'];
        $recoveryBps = $scenario['recovery_pct_bps'];
        if ($rBps === null) {
            $addMissing('scenario_refusal_unknown');
        }
        if ($qBps === null) {
            $addMissing('scenario_return_unknown');
        }
        if ($cac === null) {
            $addMissing('scenario_cac_unknown');
        }
        if ($recoveryBps === null) {
            $addMissing('recovery_pct_unknown');
        }
        if ($p !== null && $recoveryBps !== null) {
            $components['recovery_value_cop'] = self::bpsAmount($p, $recoveryBps);
        }

        // Margins and losses.
        $collection = $components['collection_fee_expected_cop'];
        $acqTotal = $components['acquisition_cop'];
        $packaging = $components['packaging_cop'];
        $handling = $components['handling_cop'];
        $outbound = $components['outbound_cop'];
        $returnFreight = $components['return_freight_cop'];

        $cmAtZeroCac = null;
        if ($p !== null && $acqTotal !== null && $outbound !== null && $collection !== null
            && $packaging !== null && $handling !== null
        ) {
            $cmAtZeroCac = $p - $acqTotal - $outbound - $collection - $packaging - $handling;
        }
        $cmKept = ($cmAtZeroCac !== null && $cac !== null) ? $cmAtZeroCac - $cac : null;
        $components['CM_kept_cop'] = $cmKept;

        $lossRtoAtZeroCac = null;
        if ($outbound !== null && $returnFreight !== null && $packaging !== null && $handling !== null) {
            $lossRtoAtZeroCac = $outbound + $returnFreight + $packaging + $handling;
        }
        $lossRto = ($lossRtoAtZeroCac !== null && $cac !== null) ? $lossRtoAtZeroCac + $cac : null;
        $components['Loss_RTO_cop'] = $lossRto;

        $lossPostdel = null;
        if ($p !== null && $components['recovery_value_cop'] !== null
            && $returnFreight !== null && $handling !== null
        ) {
            $lossPostdel = $p - $components['recovery_value_cop'] + $returnFreight + $handling;
            $components['Loss_postdel_cop'] = $lossPostdel;
        }

        $expected = static function (?int $cm, ?int $lossRtoValue, ?int $r, ?int $q, ?int $lossPost): ?int {
            if ($cm === null || $lossRtoValue === null || $r === null || $q === null || $lossPost === null) {
                return null;
            }
            $delivered = self::divRoundHalfUp((10000 - $q) * $cm - $q * $lossPost, 10000);
            return self::divRoundHalfUp((10000 - $r) * $delivered - $r * $lossRtoValue, 10000);
        };

        $eShip = $expected($cmKept, $lossRto, $rBps, $qBps, $lossPostdel);
        $components['expected_cm_ship_cop'] = $eShip;
        $eAtZeroCac = $expected($cmAtZeroCac, $lossRtoAtZeroCac, $rBps, $qBps, $lossPostdel);
        $components['expected_cm_at_zero_cac_cop'] = $eAtZeroCac;

        // Effective CAC per kept (scenario rates only).
        $cacPerKept = null;
        if ($cac !== null && $rBps !== null && $qBps !== null) {
            $denomUnits = (10000 - $rBps) * (10000 - $qBps);
            if ($denomUnits === 0) {
                $flags[] = 'cac_per_kept_undefined_zero_delivery_probability';
            } elseif ($cac <= 90000000000) {
                $g = self::gcd($denomUnits, 100000000);
                $cacPerKept = self::divRoundHalfUp($cac * intdiv(100000000, $g), intdiv($denomUnits, $g));
            }
        }
        $components['cac_per_kept_cop'] = $cacPerKept;

        // Simplified r* diagnostic (spec §3 formula).
        if ($cmKept !== null && $lossRto !== null && ($cmKept + $lossRto) > 0) {
            $components['r_star_simplified_bps'] = self::divRoundHalfUp($cmKept * 10000, $cmKept + $lossRto);
        }

        // Full r* solving E(r) = 0 through A.
        $rStar = null;
        $deliveredBracket = null;
        if ($cmKept !== null && $lossPostdel !== null && $qBps !== null) {
            $deliveredBracket = self::divRoundHalfUp(
                (10000 - $qBps) * $cmKept - $qBps * $lossPostdel,
                10000
            );
        }
        if ($deliveredBracket !== null && $lossRto !== null) {
            $denom = $deliveredBracket + $lossRto;
            if ($denom > 0) {
                $rStar = self::divRoundHalfUp($deliveredBracket * 10000, $denom);
                if ($rStar < 0) {
                    $flags[] = 'r_star_negative_no_feasible_rate';
                }
            } else {
                $flags[] = 'r_star_undefined_nonpositive_denominator';
            }
        }

        // CAC_max solving E(CAC) = 0 (see docblock algebra).
        $cacMax = null;
        if ($eAtZeroCac !== null && $rBps !== null && $qBps !== null) {
            $kNum = (10000 - $rBps) * (10000 - $qBps) + $rBps * 10000;
            if ($kNum === 0) {
                $flags[] = 'cac_max_undefined_zero_coefficient';
            } elseif ($eAtZeroCac > -90000000000 && $eAtZeroCac < 90000000000) {
                $g = self::gcd($kNum, 100000000);
                $cacMax = self::divRoundHalfUp($eAtZeroCac * intdiv(100000000, $g), intdiv($kNum, $g));
            }
        }
        if ($cacMax !== null && $cacMax <= 0) {
            $flags[] = 'cac_max_nonpositive';
        }

        $computed = $missing === [];
        if ($computed && $rStar !== null && $rStar < 0 && !in_array('r_star_negative_no_feasible_rate', $flags, true)) {
            $flags[] = 'r_star_negative_no_feasible_rate';
        }

        return [
            'identity' => $norm['identity'],
            'scenario' => $scenarioName,
            'status' => $computed ? 'computed' : 'insufficient_cost_data',
            'components' => $components,
            'missing_codes' => $missing,
            'flags' => $flags,
            'E_CM_ship_cop' => $computed ? $eShip : null,
            'CAC_max_cop' => $computed ? $cacMax : null,
            'r_star_bps' => $computed ? $rStar : null,
            'cac_per_kept_cop' => $cacPerKept,
            'config_version' => $cfg['config_version'],
            'evaluated_at' => $asOf,
        ];
    }

    /**
     * Returns [?int unit, bool present, bool malformed].
     * Row key 'declared_acquisition_cop' wins when present (even null);
     * otherwise the config map by identity, then external_id.
     */
    private static function declaredUnit(array $product, array $norm, array $cfg): array
    {
        $present = false;
        $raw = null;
        if (array_key_exists('declared_acquisition_cop', $product)) {
            $present = true;
            $raw = $product['declared_acquisition_cop'];
        } else {
            $map = $cfg['acquisition_unit_costs_cop'];
            foreach ([$norm['identity'], $norm['external_id']] as $key) {
                if ($key !== '' && array_key_exists($key, $map)) {
                    $present = true;
                    $raw = $map[$key];
                    break;
                }
                // PHP turns numeric-string keys into ints; check that form too.
                if ($key !== '' && is_numeric($key) && array_key_exists((int) $key, $map)) {
                    $present = true;
                    $raw = $map[(int) $key];
                    break;
                }
            }
        }
        if (!$present || $raw === null) {
            return [null, $present, false];
        }
        $value = self::strictInt($raw);
        if ($value === null || $value < 0 || $value > self::MAX_MONEY_COP) {
            return [null, true, true];
        }
        return [$value, true, false];
    }

    private static function parseProduct(array $product): array
    {
        $pick = static function (array $keys) use ($product): mixed {
            foreach ($keys as $key) {
                if (array_key_exists($key, $product)) {
                    return $product[$key];
                }
            }
            return null;
        };

        $identityRaw = $pick(['identity']);
        $externalRaw = $pick(['external_id']);
        $warehouseRaw = $pick(['warehouse']);

        return [
            'identity' => is_string($identityRaw) ? trim($identityRaw) : (is_int($identityRaw) ? (string) $identityRaw : ''),
            'external_id' => is_string($externalRaw) ? trim($externalRaw) : (is_int($externalRaw) ? (string) $externalRaw : ''),
            'warehouse' => is_string($warehouseRaw) && trim($warehouseRaw) !== '' ? trim($warehouseRaw) : null,
            'display_price' => self::strictInt($pick(['display_price', 'display_price_cop', 'price_cop', 'price'])),
            // suggested_price / display_stock / categories are accepted
            // stage-1 fields and deliberately never returned here: spread
            // is not margin and none of them enter the unit economics.
        ];
    }

    /** Accepts int or integer-string; floats/bools/other strings -> null. */
    private static function strictInt(mixed $value): ?int
    {
        if (is_int($value)) {
            return $value;
        }
        if (is_string($value) && preg_match('/\A-?[0-9]+\z/D', trim($value)) === 1) {
            return (int) trim($value);
        }
        return null;
    }

    private static function validateBundle(mixed $bundle): ?array
    {
        if (!is_array($bundle) || !self::exactKeys($bundle, self::LOGISTICS_BUNDLE_KEYS)) {
            return null;
        }
        foreach (self::LOGISTICS_BUNDLE_KEYS as $key) {
            $ok = $key === 'cod_pct_bps'
                ? self::optBps($bundle[$key])
                : self::optMoney($bundle[$key]);
            if (!$ok) {
                return null;
            }
        }
        $out = [];
        foreach (self::LOGISTICS_BUNDLE_KEYS as $key) {
            $out[$key] = $bundle[$key];
        }
        return $out;
    }

    private static function validateScenario(mixed $scenario): ?array
    {
        if (!is_array($scenario) || !self::exactKeys($scenario, self::SCENARIO_KEYS)) {
            return null;
        }
        if (!self::optBps($scenario['refusal_bps'])
            || !self::optBps($scenario['return_bps'])
            || !self::optMoney($scenario['cac_cop_per_dispatched'])
            || !self::optBps($scenario['recovery_pct_bps'])
        ) {
            return null;
        }
        $out = [];
        foreach (self::SCENARIO_KEYS as $key) {
            $out[$key] = $scenario[$key];
        }
        return $out;
    }

    private static function optMoney(mixed $value): bool
    {
        return $value === null
            || (is_int($value) && $value >= 0 && $value <= self::MAX_MONEY_COP);
    }

    private static function optBps(mixed $value): bool
    {
        return $value === null
            || (is_int($value) && $value >= 0 && $value <= 10000);
    }

    private static function exactKeys(array $value, array $expected): bool
    {
        $keys = array_keys($value);
        sort($keys, SORT_STRING);
        $want = $expected;
        sort($want, SORT_STRING);
        return $keys === $want;
    }

    private static function gcd(int $a, int $b): int
    {
        $a = $a < 0 ? -$a : $a;
        $b = $b < 0 ? -$b : $b;
        while ($b !== 0) {
            $t = $b;
            $b = $a % $b;
            $a = $t;
        }
        return $a === 0 ? 1 : $a;
    }

    private static function canonicalJson(mixed $value): string
    {
        $json = json_encode(self::canonicalize($value), JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
        return is_string($json) ? $json : '';
    }

    private static function canonicalize(mixed $value): mixed
    {
        if (!is_array($value)) {
            return $value;
        }
        if (array_is_list($value)) {
            return array_map(static fn(mixed $item): mixed => self::canonicalize($item), $value);
        }
        ksort($value, SORT_STRING);
        foreach ($value as $key => $item) {
            $value[$key] = self::canonicalize($item);
        }
        return $value;
    }
}

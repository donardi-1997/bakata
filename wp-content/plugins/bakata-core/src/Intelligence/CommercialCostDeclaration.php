<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * Pure operator cost-declaration contract for stage 2 (no persistence, no
 * UI, no clock/network). It builds a CommercialProfitability config from
 * sparse form-shaped values on top of the engine's own default skeleton
 * and returns CommercialProfitability::validateConfig()'s canonical
 * result (or null): the engine remains the single validator, nothing is
 * duplicated and no value is invented here.
 *
 * Provenance is a separate per-group declaration, stored apart from the
 * profitability config so the engine config hash is untouched:
 *   - verified_tariff: a dated external tariff/agreement (source_ref and
 *     captured_on are both required);
 *   - estimate: an internal estimate (no source required);
 *   - assumption: a labelled scenario prior (no source required).
 * An empty/absent provenance map is valid ({} = nothing classified yet);
 * a null leaf in the config stays pending regardless of its group class.
 *
 * Methodology authority: INTELLIGENCE-PRODUCT-SELECTION-METHODOLOGY.md
 * section 9 rows 2-5 (operator-declared config classes ii).
 */
final class CommercialCostDeclaration
{
    public const SCHEMA = 'bakata-stage2-cost-declaration-v1';

    public const CLASSES = ['verified_tariff', 'estimate', 'assumption'];

    public const CLASS_LABELS = [
        'verified_tariff' => 'Tarifa verificada (fuente y fecha)',
        'estimate' => 'Estimación interna',
        'assumption' => 'Supuesto de escenario',
    ];

    private const BUNDLE_FIELDS = [
        'outbound_cop', 'return_freight_cop', 'cod_fixed_cop', 'cod_pct_bps', 'insurance_cop',
    ];

    private const SCENARIO_FIELDS = [
        'refusal_bps', 'return_bps', 'cac_cop_per_dispatched', 'recovery_pct_bps',
    ];

    /** @return list<array{key:string,label:string,suggested_class:string,help:string}> */
    public static function groups(): array
    {
        return [
            ['key' => 'acquisition', 'label' => 'Adquisición y plataforma', 'suggested_class' => 'verified_tariff',
                'help' => 'Modo declarado y fees de plataforma según acuerdo/plan vigente.'],
            ['key' => 'logistics_default', 'label' => 'Mensajería (tarifa por defecto)', 'suggested_class' => 'verified_tariff',
                'help' => 'Tarifa de transportador con fecha de captura: flete, devolución, recaudo COD y seguro.'],
            ['key' => 'logistics_by_warehouse', 'label' => 'Mensajería por bodega', 'suggested_class' => 'verified_tariff',
                'help' => 'Sobrescribe el paquete completo por bodega exacta; null dentro del paquete = pendiente.'],
            ['key' => 'handling', 'label' => 'Embalaje y manipulación', 'suggested_class' => 'estimate',
                'help' => 'Coste interno por pedido despachado.'],
            ['key' => 'gateway', 'label' => 'Gateway de prepago', 'suggested_class' => 'verified_tariff',
                'help' => 'Tarifa publicada del proveedor de pagos con fecha de captura.'],
            ['key' => 'prepaid_mix', 'label' => 'Mezcla de prepago', 'suggested_class' => 'estimate',
                'help' => 'Fracción estimada de pedidos pagos por anticipado (bps).'],
            ['key' => 'scenarios.conservative', 'label' => 'Escenario conservador', 'suggested_class' => 'assumption',
                'help' => 'Supuestos etiquetados r/q/CAC/recuperación; nunca mediciones.'],
            ['key' => 'scenarios.base', 'label' => 'Escenario base', 'suggested_class' => 'assumption',
                'help' => 'Supuestos etiquetados r/q/CAC/recuperación; nunca mediciones.'],
            ['key' => 'scenarios.favorable', 'label' => 'Escenario favorable', 'suggested_class' => 'assumption',
                'help' => 'Supuestos etiquetados r/q/CAC/recuperación; nunca mediciones.'],
        ];
    }

    /**
     * Flat field catalogue for forms/tests. Paths use the engine skeleton
     * shape; by_warehouse paths carry the literal <label> placeholder.
     *
     * @return list<array{path:string,group:string,label:string,unit:string}>
     */
    public static function fieldCatalogue(): array
    {
        $out = [];
        $add = static function (string $path, string $group, string $label, string $unit) use (&$out): void {
            $out[] = ['path' => $path, 'group' => $group, 'label' => $label, 'unit' => $unit];
        };
        $add('acquisition.mode', 'acquisition', 'Modo de adquisición', 'enum');
        $add('acquisition.platform_fee_pct_bps', 'acquisition', 'Fee plataforma (%)', 'bps');
        $add('acquisition.platform_fee_fixed_cop', 'acquisition', 'Fee plataforma fijo', 'COP');
        foreach (self::bundleLabels() as $field => $label) {
            $add('logistics.default.' . $field, 'logistics_default', $label, $field === 'cod_pct_bps' ? 'bps' : 'COP');
        }
        $add('logistics.by_warehouse', 'logistics_by_warehouse', 'Tabla completa por bodega (mapa JSON)', 'JSON');
        $add('acquisition_unit_costs_cop', 'acquisition', 'Costes por identity/external_id (mapa JSON)', 'JSON');
        $add('handling.packaging_cop', 'handling', 'Embalaje', 'COP');
        $add('handling.handling_cop', 'handling', 'Manipulación', 'COP');
        $add('prepaid_mix_bps', 'prepaid_mix', 'Mezcla prepago (%)', 'bps');
        $add('gateway.pct_bps', 'gateway', 'Gateway (%)', 'bps');
        $add('gateway.fixed_cop', 'gateway', 'Gateway fijo', 'COP');
        foreach (['conservative', 'base', 'favorable'] as $scenario) {
            foreach (self::scenarioLabels() as $field => $label) {
                $add(
                    'scenarios.' . $scenario . '.' . $field,
                    'scenarios.' . $scenario,
                    $label,
                    $field === 'cac_cop_per_dispatched' ? 'COP' : 'bps'
                );
            }
        }
        return $out;
    }

    /** @return array<string,string> */
    private static function bundleLabels(): array
    {
        return [
            'outbound_cop' => 'Flete de salida',
            'return_freight_cop' => 'Flete de devolución',
            'cod_fixed_cop' => 'Recaudo COD fijo',
            'cod_pct_bps' => 'Recaudo COD (%)',
            'insurance_cop' => 'Seguro',
        ];
    }

    /** @return array<string,string> */
    private static function scenarioLabels(): array
    {
        return [
            'refusal_bps' => 'Rechazo r (%)',
            'return_bps' => 'Devolución q (%)',
            'cac_cop_per_dispatched' => 'CAC por despachado',
            'recovery_pct_bps' => 'Recuperación (%)',
        ];
    }

    /**
     * Builds the canonical profitability config from sparse form values
     * (skeleton-shaped nested arrays; ''/absent leaf = null/pending).
     * $byWarehouse maps an exact warehouse label to a sparse bundle and
     * $unitCosts maps identity/external_id keys to declared unit COP.
     * $mode, when given, overrides acquisition.mode from $values.
     * Any unknown key or malformed leaf fails closed to null; ranges are
     * enforced by CommercialProfitability::validateConfig().
     */
    public static function buildConfig(
        mixed $values,
        mixed $byWarehouse = null,
        mixed $unitCosts = null,
        mixed $mode = null,
        mixed $provisional = true
    ): ?array {
        if (!is_array($values) || !is_bool($provisional)) {
            return null;
        }
        foreach (array_keys($values) as $key) {
            if (!in_array($key, ['acquisition', 'logistics', 'handling', 'scenarios', 'prepaid_mix_bps', 'gateway'], true)) {
                return null;
            }
        }
        $cfg = CommercialProfitability::defaultConfig();

        $acq = $values['acquisition'] ?? [];
        if ($acq !== [] && !is_array($acq)) {
            return null;
        }
        foreach (array_keys($acq) as $key) {
            if (!in_array($key, ['mode', 'platform_fee_pct_bps', 'platform_fee_fixed_cop'], true)) {
                return null;
            }
        }
        $modeValue = $mode ?? ($acq['mode'] ?? null);
        if ($modeValue !== null) {
            if (!is_string($modeValue) || !in_array($modeValue, ['sale_price_payable', 'unknown'], true)) {
                return null;
            }
            $cfg['acquisition']['mode'] = $modeValue;
        }
        $feePct = self::intLeaf($acq['platform_fee_pct_bps'] ?? null);
        $feeFixed = self::intLeaf($acq['platform_fee_fixed_cop'] ?? null);
        if ($feePct === false || $feeFixed === false) {
            return null;
        }
        $cfg['acquisition']['platform_fee_pct_bps'] = $feePct;
        $cfg['acquisition']['platform_fee_fixed_cop'] = $feeFixed;

        $logistics = $values['logistics'] ?? [];
        if ($logistics !== [] && !is_array($logistics)) {
            return null;
        }
        foreach (array_keys($logistics) as $key) {
            if ($key !== 'default') {
                return null;
            }
        }
        $defaultBundle = self::buildBundle($logistics['default'] ?? []);
        if ($defaultBundle === false) {
            return null;
        }
        $cfg['logistics']['default'] = $defaultBundle;

        if ($byWarehouse !== null) {
            if (!is_array($byWarehouse)) {
                return null;
            }
            $warehouses = [];
            foreach ($byWarehouse as $label => $bundle) {
                if (!is_string($label)) {
                    return null;
                }
                $label = trim($label);
                if ($label === '' || strlen($label) > 128) {
                    return null;
                }
                if (array_key_exists($label, $warehouses)) {
                    return null;
                }
                $built = self::buildBundle($bundle);
                if ($built === false) {
                    return null;
                }
                $warehouses[$label] = $built;
            }
            $cfg['logistics']['by_warehouse'] = $warehouses;
        }

        if ($unitCosts !== null) {
            if (!is_array($unitCosts)) {
                return null;
            }
            $costs = [];
            foreach ($unitCosts as $key => $value) {
                $keyStr = is_int($key) ? (string) $key : $key;
                if (!is_string($keyStr) || $keyStr === '' || strlen($keyStr) > 128) {
                    return null;
                }
                $leaf = self::intLeaf($value);
                if ($leaf === false) {
                    return null;
                }
                $costs[$keyStr] = $leaf;
            }
            $cfg['acquisition_unit_costs_cop'] = $costs;
        }

        $handling = $values['handling'] ?? [];
        if ($handling !== [] && !is_array($handling)) {
            return null;
        }
        foreach (array_keys($handling) as $key) {
            if (!in_array($key, ['packaging_cop', 'handling_cop'], true)) {
                return null;
            }
        }
        $packaging = self::intLeaf($handling['packaging_cop'] ?? null);
        $handlingCop = self::intLeaf($handling['handling_cop'] ?? null);
        if ($packaging === false || $handlingCop === false) {
            return null;
        }
        $cfg['handling']['packaging_cop'] = $packaging;
        $cfg['handling']['handling_cop'] = $handlingCop;

        $scenarios = $values['scenarios'] ?? [];
        if ($scenarios !== [] && !is_array($scenarios)) {
            return null;
        }
        foreach ($scenarios as $name => $scenario) {
            if (!in_array($name, ['conservative', 'base', 'favorable'], true) || !is_array($scenario)) {
                return null;
            }
            foreach (array_keys($scenario) as $key) {
                if (!in_array($key, self::SCENARIO_FIELDS, true)) {
                    return null;
                }
            }
            foreach (self::SCENARIO_FIELDS as $field) {
                $leaf = self::intLeaf($scenario[$field] ?? null);
                if ($leaf === false) {
                    return null;
                }
                $cfg['scenarios'][$name][$field] = $leaf;
            }
        }

        $prepaid = self::intLeaf($values['prepaid_mix_bps'] ?? null);
        if ($prepaid === false) {
            return null;
        }
        $cfg['prepaid_mix_bps'] = $prepaid;

        $gateway = $values['gateway'] ?? null;
        if ($gateway !== null) {
            if (!is_array($gateway)) {
                return null;
            }
            foreach (array_keys($gateway) as $key) {
                if (!in_array($key, ['pct_bps', 'fixed_cop'], true)) {
                    return null;
                }
            }
            $gwPct = self::intLeaf($gateway['pct_bps'] ?? null);
            $gwFixed = self::intLeaf($gateway['fixed_cop'] ?? null);
            if ($gwPct === false || $gwFixed === false) {
                return null;
            }
            $cfg['gateway'] = ($gwPct === null && $gwFixed === null)
                ? null
                : ['pct_bps' => $gwPct, 'fixed_cop' => $gwFixed];
        }

        $cfg['provisional'] = $provisional;
        if (!$provisional && !self::completeForNonProvisional($cfg)) {
            return null;
        }
        return CommercialProfitability::validateConfig($cfg);
    }

    /**
     * Validates the per-group provenance map. null/[] canonicalize to [].
     * verified_tariff requires source_ref and captured_on; any captured_on
     * present must be a real YYYY-MM-DD date. Unknown groups/keys fail
     * closed to null.
     */
    public static function validateProvenance(mixed $provenance): ?array
    {
        if ($provenance === null) {
            return [];
        }
        if (!is_array($provenance)) {
            return null;
        }
        $known = array_column(self::groups(), 'key');
        foreach (array_keys($provenance) as $key) {
            if (!in_array($key, $known, true)) {
                return null;
            }
        }
        $out = [];
        foreach (self::groups() as $group) {
            $key = $group['key'];
            if (!array_key_exists($key, $provenance)) {
                continue;
            }
            $entry = $provenance[$key];
            if (!is_array($entry)) {
                return null;
            }
            foreach (array_keys($entry) as $subKey) {
                if (!in_array($subKey, ['class', 'source_ref', 'captured_on', 'note'], true)) {
                    return null;
                }
            }
            $class = $entry['class'] ?? null;
            if (!is_string($class) || !in_array($class, self::CLASSES, true)) {
                return null;
            }
            $sourceRef = self::optText($entry['source_ref'] ?? null, 160, true);
            $capturedOn = $entry['captured_on'] ?? null;
            $note = self::optText($entry['note'] ?? null, 280, false);
            if ($sourceRef === false || ($sourceRef !== null && !self::token($sourceRef, 160)) || $note === false) {
                return null;
            }
            if ($capturedOn !== null && $capturedOn !== '') {
                if (is_string($capturedOn)) {
                    $capturedOn = trim($capturedOn);
                }
                if (!is_string($capturedOn) || !self::isDate($capturedOn)) {
                    return null;
                }
            } else {
                $capturedOn = null;
            }
            if ($class === 'verified_tariff' && ($sourceRef === null || $capturedOn === null)) {
                return null;
            }
            $clean = ['class' => $class];
            if ($sourceRef !== null) {
                $clean['source_ref'] = $sourceRef;
            }
            if ($capturedOn !== null) {
                $clean['captured_on'] = $capturedOn;
            }
            if ($note !== null) {
                $clean['note'] = $note;
            }
            $out[$key] = $clean;
        }
        return $out;
    }

    /**
     * Option envelope used by the store. The profitability hash binds the
     * labels to the exact cost config without changing that config's own
     * engine hash or mixing provenance into its validation schema.
     *
     * @return array{schema:string,profitability_config_sha256:string,groups:array}|null
     */
    public static function validateProvenanceEnvelope(mixed $envelope): ?array
    {
        if (!is_array($envelope)
            || !self::exactKeys($envelope, ['schema', 'profitability_config_sha256', 'groups'])
            || ($envelope['schema'] ?? null) !== self::SCHEMA
            || !self::hash64($envelope['profitability_config_sha256'] ?? null)
        ) {
            return null;
        }
        $groups = self::validateProvenance($envelope['groups'] ?? null);
        if ($groups === null) {
            return null;
        }
        return [
            'schema' => self::SCHEMA,
            'profitability_config_sha256' => strtolower((string) $envelope['profitability_config_sha256']),
            'groups' => $groups,
        ];
    }

    /**
     * Coverage summary over a validated profitability config: per group,
     * how many catalogue fields carry a declared (non-null) value and
     * which provenance class covers the group ('not_declared' when the
     * group has no provenance entry). Pure counting; no new semantics.
     *
     * @return array{groups:array<string,array{class:string,declared:int,total:int}>,groups_complete:int,groups_total:int}
     */
    public static function summarize(array $profitabilityConfig, ?array $provenance): array
    {
        $provenance = self::validateProvenance($provenance) ?? [];
        $count = static fn(array $values): int => count(array_filter($values, static fn($v) => $v !== null));
        $bundleTotal = count(self::BUNDLE_FIELDS);

        $perGroup = [
            'acquisition' => [
                ($profitabilityConfig['acquisition']['mode'] ?? null) === 'sale_price_payable' ? 1 : null,
                $profitabilityConfig['acquisition']['platform_fee_pct_bps'] ?? null,
                $profitabilityConfig['acquisition']['platform_fee_fixed_cop'] ?? null,
            ],
            'logistics_default' => array_values($profitabilityConfig['logistics']['default'] ?? []),
            'logistics_by_warehouse' => [],
            'handling' => array_values($profitabilityConfig['handling'] ?? []),
            'gateway' => $profitabilityConfig['gateway'] === null
                ? [null, null]
                : array_values($profitabilityConfig['gateway']),
            'prepaid_mix' => [$profitabilityConfig['prepaid_mix_bps'] ?? null],
        ];
        $warehouseTotal = 0;
        foreach (($profitabilityConfig['logistics']['by_warehouse'] ?? []) as $bundle) {
            $warehouseTotal += $bundleTotal;
            $perGroup['logistics_by_warehouse'] = array_merge(
                $perGroup['logistics_by_warehouse'],
                is_array($bundle) ? array_values($bundle) : []
            );
        }
        foreach (['conservative', 'base', 'favorable'] as $name) {
            $perGroup['scenarios.' . $name] = array_values($profitabilityConfig['scenarios'][$name] ?? []);
        }
        // acquisition.mode 'unknown' is the skeleton sentinel for
        // "not declared"; it must not count as a declared field.
        $perGroup['acquisition'][0] = ($profitabilityConfig['acquisition']['mode'] ?? null) === 'sale_price_payable' ? 1 : null;

        $groups = [];
        $complete = 0;
        foreach (self::groups() as $group) {
            $key = $group['key'];
            $values = $perGroup[$key] ?? [];
            $total = $key === 'logistics_by_warehouse' ? $warehouseTotal : count($values);
            $declared = $count($values);
            if ($total > 0 && $declared === $total) {
                ++$complete;
            }
            $groups[$key] = [
                'class' => (string) ($provenance[$key]['class'] ?? 'not_declared'),
                'declared' => $declared,
                'total' => $total,
            ];
        }
        return [
            'groups' => $groups,
            'groups_complete' => $complete,
            'groups_total' => count($groups),
        ];
    }

    /**
     * Initial commercial proposal from official tariff research
     * (docs/intelligence-cost-configuration-proposal-2026-12-16.md).
     * It mixes VERIFIED public rates (Interrapidísimo COD 5%, Mercado Pago
     * 329 bps + 800 COP) with HYPOTHESIS scenario priors: it is meant for
     * simulation only and must never be persisted as confirmed costs
     * without operator approval. Kept identical to the documented JSON
     * (its canonical sha is asserted in the contract test).
     */
    public static function initialProposal(): array
    {
        return [
            'schema' => CommercialProfitability::SCHEMA,
            'config_version' => 'profitability-0.1.0',
            'acquisition' => ['mode' => 'unknown', 'platform_fee_pct_bps' => null, 'platform_fee_fixed_cop' => null],
            'acquisition_unit_costs_cop' => [],
            'logistics' => [
                'default' => ['outbound_cop' => null, 'return_freight_cop' => null, 'cod_fixed_cop' => null, 'cod_pct_bps' => 500, 'insurance_cop' => null],
                'by_warehouse' => [],
            ],
            'handling' => ['packaging_cop' => null, 'handling_cop' => null],
            'scenarios' => [
                'conservative' => ['refusal_bps' => 3000, 'return_bps' => null, 'cac_cop_per_dispatched' => 30000, 'recovery_pct_bps' => null],
                'base' => ['refusal_bps' => 2200, 'return_bps' => null, 'cac_cop_per_dispatched' => 25000, 'recovery_pct_bps' => null],
                'favorable' => ['refusal_bps' => 1500, 'return_bps' => null, 'cac_cop_per_dispatched' => 20000, 'recovery_pct_bps' => null],
            ],
            'prepaid_mix_bps' => null,
            'gateway' => ['pct_bps' => 329, 'fixed_cop' => 800],
            'provisional' => true,
        ];
    }

    /**
     * Decodes an advanced form map (warehouses / unit costs).
     * json_decode('{}') and json_decode('[]') both yield [], so an empty
     * array is accepted (it means "no entries"); key validation stays in
     * buildConfig(). Non-empty JSON lists are rejected.
     *
     * @return array<string,mixed>|false
     */
    public static function decodeAdvancedMap(string $raw): array|false
    {
        if (trim($raw) === '') {
            return [];
        }
        $decoded = json_decode($raw, true, 12);
        if (!is_array($decoded)) {
            return false;
        }
        if ($decoded !== [] && array_is_list($decoded)) {
            return false;
        }
        return $decoded;
    }

    /** @return array<string,?int>|false */
    private static function buildBundle(mixed $bundle): array|false
    {
        if ($bundle === null || $bundle === []) {
            $out = [];
            foreach (self::BUNDLE_FIELDS as $field) {
                $out[$field] = null;
            }
            return $out;
        }
        if (!is_array($bundle)) {
            return false;
        }
        foreach (array_keys($bundle) as $key) {
            if (!in_array($key, self::BUNDLE_FIELDS, true)) {
                return false;
            }
        }
        $out = [];
        foreach (self::BUNDLE_FIELDS as $field) {
            $leaf = self::intLeaf($bundle[$field] ?? null);
            if ($leaf === false) {
                return false;
            }
            $out[$field] = $leaf;
        }
        return $out;
    }

    private static function completeForNonProvisional(array $cfg): bool
    {
        if (($cfg['acquisition']['mode'] ?? null) !== 'sale_price_payable'
            || $cfg['acquisition']['platform_fee_pct_bps'] === null
            || $cfg['acquisition']['platform_fee_fixed_cop'] === null
            || $cfg['prepaid_mix_bps'] === null
        ) {
            return false;
        }
        foreach (($cfg['logistics']['default'] ?? []) as $value) {
            if ($value === null) {
                return false;
            }
        }
        foreach (($cfg['handling'] ?? []) as $value) {
            if ($value === null) {
                return false;
            }
        }
        foreach (['conservative', 'base', 'favorable'] as $scenario) {
            foreach (($cfg['scenarios'][$scenario] ?? []) as $value) {
                if ($value === null) {
                    return false;
                }
            }
        }
        if ($cfg['prepaid_mix_bps'] > 0) {
            if (!is_array($cfg['gateway']) || $cfg['gateway']['pct_bps'] === null || $cfg['gateway']['fixed_cop'] === null) {
                return false;
            }
        }
        if (is_array($cfg['gateway'])
            && ($cfg['gateway']['pct_bps'] === null || $cfg['gateway']['fixed_cop'] === null)
        ) {
            return false;
        }
        foreach (($cfg['logistics']['by_warehouse'] ?? []) as $bundle) {
            foreach ($bundle as $value) {
                if ($value === null) {
                    return false;
                }
            }
        }
        return true;
    }

    /** int, digit-string or ''/null -> ?int; anything else -> false. */
    private static function intLeaf(mixed $value): int|null|false
    {
        if ($value === null || $value === '') {
            return null;
        }
        if (is_int($value)) {
            return $value;
        }
        if (is_string($value) && preg_match('/\A-?[0-9]+\z/D', trim($value)) === 1) {
            return (int) trim($value);
        }
        return false;
    }

    /** Trimmed non-empty text up to $max, null when absent/blank, false when malformed. */
    private static function optText(mixed $value, int $max, bool $blankIsNull): string|null|false
    {
        if ($value === null || $value === '') {
            return $blankIsNull ? null : null;
        }
        if (!is_string($value)) {
            return false;
        }
        $text = trim($value);
        if ($text === '') {
            return null;
        }
        return strlen($text) <= $max ? $text : false;
    }

    private static function isDate(string $value): bool
    {
        if (preg_match('/\A(\d{4})-(\d{2})-(\d{2})\z/D', $value, $m) !== 1) {
            return false;
        }
        return checkdate((int) $m[2], (int) $m[3], (int) $m[1]);
    }

    private static function token(string $value, int $max): bool
    {
        return $value !== '' && strlen($value) <= $max
            && preg_match('/\A[A-Za-z0-9._:-]+\z/D', $value) === 1;
    }

    private static function exactKeys(array $value, array $expected): bool
    {
        $actual = array_keys($value);
        sort($actual, SORT_STRING);
        $wanted = $expected;
        sort($wanted, SORT_STRING);
        return $actual === $wanted;
    }

    private static function hash64(mixed $value): bool
    {
        return is_string($value) && preg_match('/\A[a-f0-9]{64}\z/D', $value) === 1;
    }
}

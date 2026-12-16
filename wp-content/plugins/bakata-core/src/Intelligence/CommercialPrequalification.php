<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * Pure commercial prequalification of visible-catalog observations.
 *
 * No persistence, clock, randomness or floats: the caller supplies $asOf
 * and a validated config. Digest/identity verification stays caller-side
 * (precedent FunnelPanel / VisibleCatalogQuality throw on mismatch);
 * normalize() only shape-maps fields with strict types. An unparseable
 * observed_at yields observed_ts=null and fires observacion_invalida
 * (blocking, missing_data) instead of any freshness rule.
 */
final class CommercialPrequalification
{
    public const SCHEMA = 'bakata-prequal-rules-v1';
    public const OPTION = 'bakata_prequal_rules_v1';

    /**
     * Explicit non-rules in v1: never fire. Currency, variant, acquisition
     * cost, shipping and market evidence are stage-2 concerns; image and
     * description have no source field and remain deferred.
     */
    public const EXPLICIT_NON_RULES = [
        'currency_unverified',
        'variant_unresolved',
        'acquisition_cost_unknown',
        'shipping_cost_unknown',
        'market_evidence_missing',
        'image_missing',
        'description_missing',
    ];

    /** Every code the v1 catalog can fire, in catalog order. */
    public const RULE_CODES = [
        'identidad_invalida',
        'observacion_invalida',
        'observacion_futura',
        'observacion_caducada',
        'observacion_muy_antigua',
        'precio_mostrado_ausente',
        'precio_mostrado_cero',
        'precio_sugerido_ausente',
        'precio_sugerido_cero',
        'sin_margen_sugerido',
        'diferencia_insuficiente',
        'sugerido_fuera_de_rango',
        'stock_desconocido',
        'stock_cero',
        'stock_bajo',
        'categoria_ausente',
        'bodega_ausente',
        'sku_ausente',
        'titulo_ausente',
        'tienda_ausente',
        'sku_duplicado_sospechoso',
    ];

    /**
     * Provisional thresholds calibrated by percentile from the
     * bk_catalog_stats host pass (n=9988 latest rows): min_stock is p25 of
     * positive stock (29; median 99, p75 223), the suggested bounds are
     * p25/p75 of positive suggested prices (32700/90000), and
     * min_spread_cop is the p50 spread where both prices are positive
     * (23000; p25 11000, p75 39900). Joint APTO rate measured on the
     * first live evaluation (2026-12-16, n=9988: apto 372 = 3.7%,
     * en_observacion 8876, descartado_temporal 740): the engine's
     * technical validity is accredited (deterministic rules, persisted
     * idempotent evaluation, live counts verified), while these four
     * observation-tier thresholds REMAIN provisional pending operator
     * review of the stale-observation wave and the spread cut impact.
     * MINOR bump to 1.1.0: threshold values changed, semantics unchanged.
     */
    public static function defaultConfig(): array
    {
        return [
            'schema' => self::SCHEMA,
            'rules_version' => 'prequal-1.1.0',
            'thresholds' => [
                'min_stock' => 29,
                'min_suggested_cop' => 32700,
                'max_suggested_cop' => 90000,
                'min_spread_cop' => 23000,
            ],
            'freshness' => [
                'max_age_seconds' => 86400,
                'very_old_seconds' => 604800,
                'future_skew_seconds' => 300,
            ],
            'duplicates' => ['min_sku_count' => 2],
            'outliers' => ['enabled' => false],
            // Percentile-calibrated from bk_catalog_stats (see above); observation-tier thresholds remain provisional pending operator review (joint APTO rate measured 2026-12-16: 372/9988).
            'provisional' => [
                'min_stock' => true,
                'min_suggested_cop' => true,
                'max_suggested_cop' => true,
                'min_spread_cop' => true,
            ],
        ];
    }

    /** Fail-closed: exact keys and sane integer ranges, or null. */
    public static function validateConfig(mixed $config): ?array
    {
        if (!is_array($config)
            || !self::exactKeys($config, ['schema', 'rules_version', 'thresholds', 'freshness', 'duplicates', 'outliers', 'provisional'])
            || ($config['schema'] ?? null) !== self::SCHEMA
            || !is_string($config['rules_version'] ?? null)
            || preg_match('/\Aprequal-\d+\.\d+\.\d+\z/D', $config['rules_version']) !== 1
            || !is_array($config['thresholds'] ?? null)
            || !self::exactKeys($config['thresholds'], ['min_stock', 'min_suggested_cop', 'max_suggested_cop', 'min_spread_cop'])
            || !self::intInRange($config['thresholds']['min_stock'], 0, 1000000)
            || !self::intInRange($config['thresholds']['min_suggested_cop'], 0, 10000000000)
            || !self::intInRange($config['thresholds']['max_suggested_cop'], 0, 10000000000)
            || !self::intInRange($config['thresholds']['min_spread_cop'], 0, 10000000000)
            || $config['thresholds']['min_suggested_cop'] > $config['thresholds']['max_suggested_cop']
            || !is_array($config['freshness'] ?? null)
            || !self::exactKeys($config['freshness'], ['max_age_seconds', 'very_old_seconds', 'future_skew_seconds'])
            || !self::intInRange($config['freshness']['max_age_seconds'], 60, 2592000)
            || !self::intInRange($config['freshness']['very_old_seconds'], 60, 2592000)
            || $config['freshness']['very_old_seconds'] < $config['freshness']['max_age_seconds']
            || !self::intInRange($config['freshness']['future_skew_seconds'], 0, 86400)
            || !is_array($config['duplicates'] ?? null)
            || !self::exactKeys($config['duplicates'], ['min_sku_count'])
            || !self::intInRange($config['duplicates']['min_sku_count'], 1, 1000000)
            || !is_array($config['outliers'] ?? null)
            || !self::exactKeys($config['outliers'], ['enabled'])
            || !is_bool($config['outliers']['enabled'])
            || !is_array($config['provisional'] ?? null)
            || !self::exactKeys($config['provisional'], ['min_stock', 'min_suggested_cop', 'max_suggested_cop', 'min_spread_cop'])
        ) {
            return null;
        }
        foreach ($config['provisional'] as $flag) {
            if (!is_bool($flag)) {
                return null;
            }
        }
        // Rebuild in canonical order so strict equality is order-insensitive.
        return [
            'schema' => self::SCHEMA,
            'rules_version' => $config['rules_version'],
            'thresholds' => [
                'min_stock' => $config['thresholds']['min_stock'],
                'min_suggested_cop' => $config['thresholds']['min_suggested_cop'],
                'max_suggested_cop' => $config['thresholds']['max_suggested_cop'],
                'min_spread_cop' => $config['thresholds']['min_spread_cop'],
            ],
            'freshness' => [
                'max_age_seconds' => $config['freshness']['max_age_seconds'],
                'very_old_seconds' => $config['freshness']['very_old_seconds'],
                'future_skew_seconds' => $config['freshness']['future_skew_seconds'],
            ],
            'duplicates' => ['min_sku_count' => $config['duplicates']['min_sku_count']],
            'outliers' => ['enabled' => $config['outliers']['enabled']],
            'provisional' => [
                'min_stock' => $config['provisional']['min_stock'],
                'min_suggested_cop' => $config['provisional']['min_suggested_cop'],
                'max_suggested_cop' => $config['provisional']['max_suggested_cop'],
                'min_spread_cop' => $config['provisional']['min_spread_cop'],
            ],
        ];
    }

    public static function configSha256(array $config): string
    {
        return hash('sha256', self::canonicalJson($config));
    }

    /** Reads the JSON-string option; fails closed to null on missing/invalid. */
    public static function loadConfig(): ?array
    {
        if (!function_exists('get_option')) {
            return null;
        }
        try {
            $raw = get_option(self::OPTION);
        } catch (\Throwable) {
            return null;
        }
        if (is_array($raw)) {
            return self::validateConfig($raw);
        }
        if (!is_string($raw) || $raw === '') {
            return null;
        }
        $decoded = json_decode($raw, true, 12);
        return is_array($decoded) ? self::validateConfig($decoded) : null;
    }

    /**
     * Shape-maps a visible-catalog row
     * ['identity','observed_at','digest','payload'=>decoded assoc].
     * No digest/identity verification here (caller-side). Invalid
     * observed_at format yields observed_ts=null.
     */
    public static function normalize(array $row): array
    {
        return self::internalFrom($row);
    }

    public static function evaluate(array $normalized, array $config, int $asOf, array $batchContext = []): array
    {
        $cfg = self::validateConfig($config) ?? self::defaultConfig();
        $n = self::internalFrom($normalized);
        $t = $cfg['thresholds'];
        $f = $cfg['freshness'];

        $dupRaw = $batchContext['sku_duplicate_count'] ?? 0;
        $dupCount = self::intOrNull($dupRaw) ?? 0;
        if ($dupCount < 0) {
            $dupCount = 0;
        }

        $age = $n['observed_ts'] !== null ? $asOf - $n['observed_ts'] : null;
        $display = $n['display_price'];
        $suggested = $n['suggested_price'];
        $stock = $n['display_stock'];
        $spread = ($display !== null && $suggested !== null) ? $suggested - $display : null;

        $reasons = [];
        $add = static function (string $code, string $label, string $severity, string $failureClass, mixed $observed, mixed $threshold, ?string $unit, array $detail, string $message) use (&$reasons): void {
            $reasons[] = [
                'code' => $code,
                'label_es' => $label,
                'severity' => $severity,
                'failure_class' => $failureClass,
                'observed_value' => $observed,
                'threshold' => $threshold,
                'unit' => $unit,
                'detail' => $detail,
                'message_es' => $message,
            ];
        };

        $missingIdentity = [];
        if ($n['external_id'] === '') {
            $missingIdentity[] = 'external_id';
        }
        if ($n['store'] === '') {
            $missingIdentity[] = 'store';
        }
        if ($n['title'] === '') {
            $missingIdentity[] = 'title';
        }
        if ($n['identity'] === '') {
            $missingIdentity[] = 'identity';
        }
        if ($missingIdentity !== []) {
            $add('identidad_invalida', 'Identidad inválida', 'blocking', 'missing_data', null, null, null,
                ['missing_fields' => $missingIdentity],
                'Identidad inválida: faltan campos requeridos (' . implode(', ', $missingIdentity) . ').');
        }

        if ($n['observed_ts'] === null) {
            $add('observacion_invalida', 'Observación inválida', 'blocking', 'missing_data',
                $n['observed_at'] !== '' ? $n['observed_at'] : null, null, 'segundos', [],
                'Fecha de observación inválida: no se pudo interpretar la fecha de observación.');
        } elseif ($age < -$f['future_skew_seconds']) {
            $add('observacion_futura', 'Observación futura', 'blocking', 'missing_data', $age, $f['future_skew_seconds'], 'segundos', [],
                'Observación futura: antigüedad de ' . $age . ' segundos, por debajo de -' . $f['future_skew_seconds'] . ' segundos permitidos.');
        } elseif ($age > $f['max_age_seconds']) {
            $add('observacion_caducada', 'Observación caducada', 'blocking', 'missing_data', $age, $f['max_age_seconds'], 'segundos', [],
                'Observación caducada: antigüedad de ' . $age . ' segundos supera el máximo de ' . $f['max_age_seconds'] . ' segundos.');
        }
        if ($age !== null && $age > $f['very_old_seconds']) {
            $add('observacion_muy_antigua', 'Observación muy antigua', 'observation', 'missing_data', $age, $f['very_old_seconds'], 'segundos', [],
                'Observación muy antigua: antigüedad de ' . $age . ' segundos supera el máximo de ' . $f['very_old_seconds'] . ' segundos.');
        }

        if ($display === null) {
            $add('precio_mostrado_ausente', 'Precio mostrado ausente', 'blocking', 'missing_data', null, null, 'COP', [],
                'Precio mostrado ausente: no hay precio mostrado registrado.');
        } elseif ($display === 0) {
            $add('precio_mostrado_cero', 'Precio mostrado en cero', 'blocking', 'missing_data', 0, 0, 'COP', [],
                'Precio mostrado en cero: el valor debe ser mayor que 0 COP.');
        }

        if ($suggested === null) {
            $add('precio_sugerido_ausente', 'Precio sugerido ausente', 'blocking', 'missing_data', null, null, 'COP', [],
                'Precio sugerido ausente: no hay precio sugerido registrado.');
        } elseif ($suggested === 0) {
            $add('precio_sugerido_cero', 'Precio sugerido en cero', 'blocking', 'missing_data', 0, 0, 'COP', [],
                'Precio sugerido en cero: el valor debe ser mayor que 0 COP.');
        }

        if ($display !== null && $suggested !== null && $display > 0 && $suggested > 0 && $spread <= 0) {
            $add('sin_margen_sugerido', 'Sin margen sugerido', 'blocking', 'confirmed_restriction', $spread, 0, 'COP',
                ['relation' => $spread < 0 ? 'lt' : 'eq'],
                'Sin margen sugerido: diferencia de ' . $spread . ' COP no es mayor que 0 COP.');
        } elseif ($spread !== null && $spread > 0 && $spread < $t['min_spread_cop']) {
            $add('diferencia_insuficiente', 'Diferencia insuficiente', 'observation', 'unverified_risk', $spread, $t['min_spread_cop'], 'COP', [],
                'Diferencia insuficiente: diferencia de ' . $spread . ' COP por debajo del mínimo de ' . $t['min_spread_cop'] . ' COP.');
        }

        if ($suggested !== null && $suggested > 0 && ($suggested < $t['min_suggested_cop'] || $suggested > $t['max_suggested_cop'])) {
            $below = $suggested < $t['min_suggested_cop'];
            $add('sugerido_fuera_de_rango', 'Precio sugerido fuera de rango', 'observation', 'unverified_risk', $suggested,
                $below ? $t['min_suggested_cop'] : $t['max_suggested_cop'], 'COP',
                ['side' => $below ? 'below' : 'above', 'min_suggested_cop' => $t['min_suggested_cop'], 'max_suggested_cop' => $t['max_suggested_cop']],
                $below
                    ? 'Precio sugerido fuera de rango: ' . $suggested . ' COP está por debajo del mínimo de ' . $t['min_suggested_cop'] . ' COP.'
                    : 'Precio sugerido fuera de rango: ' . $suggested . ' COP está por encima del máximo de ' . $t['max_suggested_cop'] . ' COP.');
        }

        if ($stock === null || $stock < 0) {
            $add('stock_desconocido', 'Stock desconocido', 'blocking', 'missing_data', $stock, null, 'unidades', [],
                $stock === null
                    ? 'Stock desconocido: no hay stock registrado.'
                    : 'Stock desconocido: stock inválido de ' . $stock . ' unidades.');
        } elseif ($stock === 0) {
            $add('stock_cero', 'Stock en cero', 'blocking', 'confirmed_restriction', 0, 0, 'unidades', [],
                'Stock en cero: se requiere stock mayor que 0 unidades.');
        } elseif ($stock < $t['min_stock']) {
            $add('stock_bajo', 'Stock bajo', 'observation', 'unverified_risk', $stock, $t['min_stock'], 'unidades', [],
                'Stock bajo: ' . $stock . ' unidades por debajo del mínimo de ' . $t['min_stock'] . ' unidades.');
        }

        if ($n['categories'] === []) {
            $add('categoria_ausente', 'Categoría ausente', 'observation', 'missing_data', [], null, null, [],
                'Categoría ausente: no hay categorías registradas.');
        }
        if ($n['warehouse'] === null) {
            $add('bodega_ausente', 'Bodega ausente', 'observation', 'missing_data', null, null, null, [],
                'Bodega ausente: no hay bodega registrada.');
        }
        if ($n['sku'] === null) {
            $add('sku_ausente', 'SKU ausente', 'observation', 'missing_data', null, null, null, [],
                'SKU ausente: no hay SKU registrado.');
        }
        if ($n['title'] === '') {
            $add('titulo_ausente', 'Título ausente', 'blocking', 'missing_data', null, null, null, [],
                'Título ausente: no hay título registrado.');
        }
        if ($n['store'] === '') {
            $add('tienda_ausente', 'Tienda ausente', 'blocking', 'missing_data', null, null, null, [],
                'Tienda ausente: no hay tienda registrada.');
        }
        if ($n['sku'] !== null && $dupCount > $cfg['duplicates']['min_sku_count']) {
            $add('sku_duplicado_sospechoso', 'SKU duplicado sospechoso', 'observation', 'unverified_risk', $dupCount, $cfg['duplicates']['min_sku_count'], 'ocurrencias', [],
                'SKU duplicado sospechoso: SKU repetido ' . $dupCount . ' veces, por encima del umbral de ' . $cfg['duplicates']['min_sku_count'] . '.');
        }

        usort($reasons, static fn(array $a, array $b): int => strcmp($a['code'], $b['code']));

        // Freshness shield: stale/future evidence cannot confirm a current
        // restriction; confirmed reasons stay listed but are downgraded.
        $fired = array_column($reasons, 'code');
        $shield = in_array('observacion_caducada', $fired, true) || in_array('observacion_futura', $fired, true);
        if ($shield) {
            foreach ($reasons as &$reason) {
                if ($reason['failure_class'] === 'confirmed_restriction') {
                    $reason['detail']['downgraded_by_freshness'] = true;
                }
            }
            unset($reason);
        }

        $byClass = ['missing_data' => [], 'confirmed_restriction' => [], 'unverified_risk' => []];
        foreach ($reasons as $reason) {
            $byClass[$reason['failure_class']][] = $reason['code'];
        }
        $hasConfirmed = $byClass['confirmed_restriction'] !== [] && !$shield;
        $status = $hasConfirmed ? 'descartado_temporal' : ($reasons !== [] ? 'en_observacion' : 'apto');
        $primaryClass = null;
        if ($status === 'descartado_temporal') {
            $primaryClass = 'confirmed_restriction';
        } elseif ($byClass['missing_data'] !== []) {
            $primaryClass = 'missing_data';
        } elseif ($byClass['unverified_risk'] !== []) {
            $primaryClass = 'unverified_risk';
        } elseif ($byClass['confirmed_restriction'] !== []) {
            $primaryClass = 'confirmed_restriction';
        }

        $reconsider = ['new_observation'];
        foreach ($reasons as $reason) {
            $token = self::reconsiderFor($reason['code']);
            if (!in_array($token, $reconsider, true)) {
                $reconsider[] = $token;
            }
        }

        $configSha = self::configSha256($cfg);
        $snapshotSha = hash('sha256', self::canonicalJson($n));
        $evaluationId = hash('sha256', self::canonicalJson([
            'identity' => $n['identity'],
            'observed_at' => $n['observed_at'],
            'digest' => $n['digest'],
            'input_snapshot_sha256' => $snapshotSha,
            'rules_version' => $cfg['rules_version'],
            'config_sha256' => $configSha,
            'as_of' => $asOf,
        ]));

        return [
            'evaluation_id' => $evaluationId,
            'identity' => $n['identity'],
            'candidate_id' => 'observed:dropify:' . $n['identity'],
            'external_id' => $n['external_id'],
            'sku' => $n['sku'],
            'store' => $n['store'],
            'supplier_store_id' => $n['supplier_store_id'],
            'warehouse' => $n['warehouse'],
            'categories' => $n['categories'],
            'status' => $status,
            'status_detail' => [
                'primary_class' => $primaryClass,
                'missing_data' => $byClass['missing_data'],
                'confirmed_restriction' => $byClass['confirmed_restriction'],
                'unverified_risk' => $byClass['unverified_risk'],
            ],
            'reasons' => $reasons,
            'rules_version' => $cfg['rules_version'],
            'config_sha256' => $configSha,
            'evaluated_at' => $asOf,
            'data_ref' => [
                'source' => 'visible_catalog',
                'identity' => $n['identity'],
                'observed_at' => $n['observed_at'],
                'payload_sha256' => $n['digest'],
                'supersedes_observed_at' => null,
            ],
            'input_snapshot_sha256' => $snapshotSha,
            'batch_context' => ['sku_duplicate_count' => $dupCount],
            'reconsider_when' => $reconsider,
            'commercial_authorized' => false,
            'coverage_verified' => false,
        ];
    }

    /**
     * Counts a candidate config over normalized rows without persisting
     * records. $batchContextFor receives each normalized row and returns
     * its batch context (or a raw sku_duplicate_count int). $aptoLimit
     * caps apto_identities; null returns all.
     */
    public static function simulate(array $normalizedRows, array $candidateConfig, int $asOf, ?callable $batchContextFor = null, ?int $aptoLimit = null): array
    {
        $cfg = self::validateConfig($candidateConfig) ?? self::defaultConfig();
        $countsByStatus = ['apto' => 0, 'en_observacion' => 0, 'descartado_temporal' => 0];
        $countsByReason = array_fill_keys(self::RULE_CODES, 0);
        $aptoIdentities = [];

        foreach ($normalizedRows as $row) {
            if (!is_array($row)) {
                continue;
            }
            $n = self::internalFrom($row);
            $context = [];
            if ($batchContextFor !== null) {
                $returned = $batchContextFor($n);
                if (is_array($returned)) {
                    $context = $returned;
                } elseif (is_int($returned)) {
                    $context = ['sku_duplicate_count' => $returned];
                }
            }
            $record = self::evaluate($n, $cfg, $asOf, $context);
            ++$countsByStatus[$record['status']];
            foreach ($record['reasons'] as $reason) {
                ++$countsByReason[$reason['code']];
            }
            if ($record['status'] === 'apto') {
                $aptoIdentities[] = $record['identity'];
            }
        }

        if ($aptoLimit !== null) {
            $aptoIdentities = array_slice($aptoIdentities, 0, max(0, $aptoLimit));
        }
        ksort($countsByReason, SORT_STRING);

        return [
            'config_sha256' => self::configSha256($cfg),
            'rules_version' => $cfg['rules_version'],
            'counts_by_status' => $countsByStatus,
            'counts_by_reason' => $countsByReason,
            'apto_identities' => $aptoIdentities,
        ];
    }

    private static function reconsiderFor(string $code): string
    {
        return match ($code) {
            'identidad_invalida' => 'identity_completed',
            'observacion_futura', 'observacion_caducada', 'observacion_muy_antigua', 'observacion_invalida' => 'new_observation',
            'precio_mostrado_ausente', 'precio_mostrado_cero', 'precio_sugerido_ausente', 'precio_sugerido_cero',
            'sin_margen_sugerido', 'diferencia_insuficiente', 'sugerido_fuera_de_rango' => 'price_updated',
            'stock_desconocido', 'stock_cero', 'stock_bajo' => 'stock_positive',
            'categoria_ausente' => 'category_completed',
            'bodega_ausente' => 'warehouse_completed',
            'sku_ausente' => 'sku_completed',
            'titulo_ausente' => 'title_completed',
            'tienda_ausente' => 'store_completed',
            'sku_duplicado_sospechoso' => 'sku_resolved',
            default => 'new_observation',
        };
    }

    private static function exactKeys(array $value, array $expected): bool
    {
        $keys = array_keys($value);
        sort($keys, SORT_STRING);
        $want = $expected;
        sort($want, SORT_STRING);
        return $keys === $want;
    }

    private static function intInRange(mixed $value, int $min, int $max): bool
    {
        return is_int($value) && $value >= $min && $value <= $max;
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

    private static function strOrEmpty(mixed $value): string
    {
        if (is_string($value)) {
            return trim($value);
        }
        return is_int($value) ? (string) $value : '';
    }

    private static function strOrNull(mixed $value): ?string
    {
        $text = self::strOrEmpty($value);
        return $text === '' ? null : $text;
    }

    private static function intOrNull(mixed $value): ?int
    {
        if (is_int($value)) {
            return $value;
        }
        if (is_string($value) && preg_match('/\A-?[0-9]+\z/D', trim($value)) === 1) {
            return (int) trim($value);
        }
        return null;
    }

    /**
     * Combined category strings (server-side implode) split on ',';
     * arrays pass through as single trimmed entries. Both trimmed,
     * empties dropped, order-preserving dedupe.
     */
    private static function categoriesFrom(mixed $value): array
    {
        if (is_string($value)) {
            $parts = explode(',', $value);
        } elseif (is_array($value)) {
            $parts = $value;
        } else {
            return [];
        }
        $out = [];
        foreach ($parts as $part) {
            if (!is_string($part) && !is_int($part)) {
                continue;
            }
            $text = trim((string) $part);
            if ($text !== '' && !in_array($text, $out, true)) {
                $out[] = $text;
            }
        }
        return $out;
    }

    private static function parseObservedAt(string $value): ?int
    {
        if ($value === '') {
            return null;
        }
        $formats = [
            '!Y-m-d\TH:i:s.u\Z',
            '!Y-m-d\TH:i:s.v\Z',
            '!Y-m-d\TH:i:s.uP',
            '!Y-m-d\TH:i:s.vP',
            '!Y-m-d\TH:i:s.u',
            '!Y-m-d\TH:i:s.v',
            '!Y-m-d\TH:i:s\Z',
            '!Y-m-d\TH:i:sP',
            '!Y-m-d\TH:i:s',
        ];
        $utc = new \DateTimeZone('UTC');
        foreach ($formats as $format) {
            $dt = \DateTimeImmutable::createFromFormat($format, $value, $utc);
            // Round-trip check rejects overflow dates PHP would roll over.
            if ($dt !== false && $dt->format(substr($format, 1)) === $value) {
                return $dt->getTimestamp();
            }
        }
        return null;
    }

    /**
     * Canonical internal shape shared by normalize() output and evaluate()
     * input. Accepts the raw row shape (payload sub-array) as well as an
     * already-normalized array; top-level keys take precedence.
     */
    private static function internalFrom(array $input): array
    {
        $payload = [];
        if (isset($input['payload']) && is_array($input['payload'])) {
            $payload = $input['payload'];
        } elseif (isset($input['payload']) && is_string($input['payload'])) {
            $decoded = json_decode($input['payload'], true, 12);
            $payload = is_array($decoded) ? $decoded : [];
        }

        $pick = static function (array $keys) use ($input, $payload): mixed {
            foreach ($keys as $key) {
                if (array_key_exists($key, $input)) {
                    return $input[$key];
                }
            }
            foreach ($keys as $key) {
                if (array_key_exists($key, $payload)) {
                    return $payload[$key];
                }
            }
            return null;
        };

        $observedAt = self::strOrEmpty($pick(['observed_at']));
        $observedTs = isset($input['observed_ts']) && is_int($input['observed_ts'])
            ? $input['observed_ts']
            : self::parseObservedAt($observedAt);

        $categories = [];
        foreach ([$input, $payload] as $source) {
            $found = false;
            foreach (['categories', 'category'] as $key) {
                if (array_key_exists($key, $source)) {
                    $categories = self::categoriesFrom($source[$key]);
                    $found = true;
                    break;
                }
            }
            if ($found) {
                break;
            }
        }

        return [
            'identity' => self::strOrEmpty($pick(['identity'])),
            'observed_at' => $observedAt,
            'observed_ts' => $observedTs,
            'digest' => self::strOrEmpty($pick(['digest', 'payload_sha256'])),
            'external_id' => self::strOrEmpty($pick(['external_id'])),
            'sku' => self::strOrNull($pick(['sku'])),
            'title' => self::strOrEmpty($pick(['title'])),
            'display_price' => self::intOrNull($pick(['display_price', 'display_price_cop', 'price_cop', 'price'])),
            'suggested_price' => self::intOrNull($pick(['suggested_price', 'suggested_price_cop', 'suggested_cop', 'suggested'])),
            'display_stock' => self::intOrNull($pick(['display_stock', 'stock_reported', 'stock'])),
            'categories' => $categories,
            'warehouse' => self::strOrNull($pick(['warehouse'])),
            'store' => self::strOrEmpty($pick(['store'])),
            'supplier_store_id' => self::strOrNull($pick(['supplier_store_id'])),
        ];
    }
}

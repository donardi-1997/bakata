<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * Stage-3 evidence manifest contract.
 *
 * This is deliberately not a market engine: it binds manually captured,
 * operator-reviewed artifacts to one Stage-2 identity and keeps the seven
 * research dimensions explicit without producing a score or a commercial
 * decision. Existing VisibleTrendRadar, MarketSnapshot and
 * ObservedMarketEvidence remain the source-specific/manual flows.
 *
 * No method performs I/O, network access, scraping, persistence, model
 * inference or WooCommerce mutation. A raw_sha256 proves which private
 * artifact was reviewed; it does not authenticate the source.
 */
final class Stage3MarketEvidenceContract
{
    public const SCHEMA = 'bakata-stage3-market-evidence-v1';

    public const DIMENSIONS = [
        'demand',
        'trends',
        'competition',
        'ad_saturation',
        'differentiation',
        'seasonality',
        'product_risk',
    ];

    public const STATUSES = [
        'not_started',
        'insufficient_evidence',
        'reviewed',
        'blocked',
    ];

    public const SOURCES = [
        'google_trends_ui' => [
            'label' => 'Google Trends web UI',
            'mode' => 'manual_snapshot',
            'url' => 'https://trends.google.com/',
            'limitations' => 'Índice relativo por solicitud; no volumen absoluto ni ventas.',
        ],
        'meta_ads_library' => [
            'label' => 'Meta Ads Library',
            'mode' => 'manual_snapshot',
            'url' => 'https://www.facebook.com/ads/library/',
            'limitations' => 'Actividad publicitaria visible; no gasto, impresiones, CAC ni conversiones.',
        ],
        'tiktok_creative_center' => [
            'label' => 'TikTok Creative Center',
            'mode' => 'manual_snapshot',
            'url' => 'https://ads.tiktok.com/business/creativecenter/',
            'limitations' => 'Ranking/creativos de ventana móvil; no demanda, ventas ni margen.',
        ],
        'mercado_libre_web' => [
            'label' => 'Mercado Libre web',
            'mode' => 'manual_snapshot',
            'url' => 'https://www.mercadolibre.com.co/',
            'limitations' => 'Listados y precios visibles; no ventas ni conversión.',
        ],
        'google_trends_rss' => [
            'label' => 'Google Trends RSS (Trending Now)',
            'mode' => 'official_public_feed',
            'url' => 'https://trends.google.com/trending/rss?geo=CO',
            'limitations' => 'Términos en tendencia por geo con cubos de tráfico; no interés de un término ausente, volumen absoluto ni ventas.',
        ],
        'mercado_libre_api' => [
            'label' => 'Mercado Libre API (MCO)',
            'mode' => 'official_api',
            'url' => 'https://api.mercadolibre.com/',
            'limitations' => 'Listados y precios autorizados; cantidades referenciales, sin ventas reales; TyC exigen uso acotado y frescura.',
        ],
        'tiktok_discovery_api' => [
            'label' => 'TikTok Discovery API',
            'mode' => 'official_api',
            'url' => 'https://business-api.tiktok.com/',
            'limitations' => 'Top hashtags con cuenta de anunciante autorizada; no demanda ni ventas por producto.',
        ],
        'stored_catalog' => [
            'label' => 'Catálogo local almacenado',
            'mode' => 'internal_snapshot',
            'url' => null,
            'limitations' => 'Estructura interna; no acredita demanda externa ni competencia total.',
        ],
        'operator_review' => [
            'label' => 'Revisión manual del operador',
            'mode' => 'manual_review',
            'url' => null,
            'limitations' => 'Juicio documentado; requiere referencia al expediente revisado.',
        ],
    ];

    private const FINDINGS = [
        'demand' => ['rising', 'stable', 'falling', 'mixed', 'unknown'],
        'trends' => ['rising', 'stable', 'falling', 'mixed', 'unknown'],
        'competition' => ['low', 'medium', 'high', 'unknown'],
        'ad_saturation' => ['low', 'medium', 'high', 'unknown'],
        'differentiation' => ['present', 'unclear', 'absent', 'unknown'],
        'seasonality' => ['seasonal', 'non_seasonal', 'unclear', 'unknown'],
        'product_risk' => ['low_observed', 'review_required', 'high_observed', 'unknown'],
    ];

    /**
     * Deterministic priority only. Layer 1 is investigated first; layers
     * 2..N remain in the same queue and are never excluded.
     */
    public static function priorityBand(int $paretoLayer): string
    {
        if ($paretoLayer < 1) {
            throw new \InvalidArgumentException('Pareto layer must be positive.');
        }
        return $paretoLayer === 1 ? 'pareto_1_first' : 'remaining_candidate';
    }

    /** @return array<string,array{label:string,mode:string,url:?string,limitations:string}> */
    public static function sourceCatalog(): array
    {
        return self::SOURCES;
    }

    /**
     * Validate and canonicalize a manifest against an explicit UTC date.
     * The returned array is suitable for hashing; invalid input returns null.
     */
    public static function validate(mixed $manifest, string $asOf): ?array
    {
        if (!self::date($asOf) || !is_array($manifest)
            || !self::exactKeys($manifest, [
                'schema', 'manifest_id', 'stage2_binding', 'captured_on',
                'operator_ref', 'sources', 'dimensions', 'relevance',
                'automated_queries', 'commercial_authorized',
                'dispatch_authorized', 'publication_authorized',
            ])
            || ($manifest['schema'] ?? null) !== self::SCHEMA
            || !self::hash64($manifest['manifest_id'] ?? null)
            || !self::date($manifest['captured_on'] ?? null)
            || (string) $manifest['captured_on'] > $asOf
            || !self::token($manifest['operator_ref'] ?? null, 128)
            || $manifest['automated_queries'] !== false
            || $manifest['commercial_authorized'] !== false
            || $manifest['dispatch_authorized'] !== false
            || $manifest['publication_authorized'] !== false
        ) {
            return null;
        }

        $binding = $manifest['stage2_binding'] ?? null;
        if (!is_array($binding) || !self::exactKeys($binding, [
            'identity', 'prequal_evaluation_id', 'population_sha256',
            'stage2_config_sha256', 'pareto_layer',
        ]) || !self::hash64($binding['identity'] ?? null)
            || !self::hash64($binding['prequal_evaluation_id'] ?? null)
            || !self::hash64($binding['population_sha256'] ?? null)
            || !self::hash64($binding['stage2_config_sha256'] ?? null)
            || !is_int($binding['pareto_layer']) || $binding['pareto_layer'] < 1
        ) {
            return null;
        }

        // Bound each source by the manifest date itself (not just $asOf):
        // digest() revalidates with captured_on as its reference date, so a
        // source captured after the manifest would make a validated
        // manifest unhashable.
        $sources = self::sources($manifest['sources'] ?? null, (string) $manifest['captured_on']);
        if ($sources === null) {
            return null;
        }
        $dimensions = self::dimensions($manifest['dimensions'] ?? null, $sources);
        if ($dimensions === null) {
            return null;
        }
        $relevance = self::relevance($manifest['relevance'] ?? null, (string) $manifest['captured_on'], $sources);
        if ($relevance === null) {
            return null;
        }
        // Canonical source order: the digest must not depend on input order.
        usort($sources, static fn(array $a, array $b): int => strcmp($a['source_ref'], $b['source_ref']));

        return [
            'schema' => self::SCHEMA,
            'manifest_id' => strtolower((string) $manifest['manifest_id']),
            'stage2_binding' => [
                'identity' => strtolower((string) $binding['identity']),
                'prequal_evaluation_id' => strtolower((string) $binding['prequal_evaluation_id']),
                'population_sha256' => strtolower((string) $binding['population_sha256']),
                'stage2_config_sha256' => strtolower((string) $binding['stage2_config_sha256']),
                'pareto_layer' => $binding['pareto_layer'],
            ],
            'captured_on' => $manifest['captured_on'],
            'operator_ref' => trim((string) $manifest['operator_ref']),
            'sources' => $sources,
            'dimensions' => $dimensions,
            'relevance' => $relevance,
            'automated_queries' => false,
            'commercial_authorized' => false,
            'dispatch_authorized' => false,
            'publication_authorized' => false,
        ];
    }

    /**
     * Stable digest of a validated manifest. The caller supplies the
     * validated result so this method cannot hash malformed input as
     * accredited evidence.
     */
    public static function digest(array $validatedManifest): string
    {
        $normalized = self::validate(
            $validatedManifest,
            (string) ($validatedManifest['captured_on'] ?? '')
        );
        if ($normalized === null) {
            throw new \InvalidArgumentException('Invalid stage-3 manifest.');
        }
        return hash('sha256', self::canonicalJson($normalized));
    }

    /** @return array{priority_band:string,pareto_layer:int,excluded:false} */
    public static function queueMetadata(int $paretoLayer): array
    {
        return [
            'priority_band' => self::priorityBand($paretoLayer),
            'pareto_layer' => $paretoLayer,
            'excluded' => false,
        ];
    }

    public const WORKSHEET_SCHEMA = 'bakata-stage3-evidence-worksheet-v1';

    public const DIMENSION_LABELS = [
        'demand' => 'Demanda',
        'trends' => 'Tendencias',
        'competition' => 'Competencia',
        'ad_saturation' => 'Saturación publicitaria',
        'differentiation' => 'Diferenciación',
        'seasonality' => 'Estacionalidad',
        'product_risk' => 'Riesgo de producto',
    ];

    /**
     * Manifest status => honest UI state. 'blocked' is shown as unavailable,
     * never as "not applicable" or as zero evidence.
     */
    public const UI_STATES = [
        'reviewed' => ['state' => 'con_evidencia', 'label' => 'Con evidencia'],
        'insufficient_evidence' => ['state' => 'ausente', 'label' => 'Ausente'],
        'not_started' => ['state' => 'pendiente', 'label' => 'Pendiente'],
        'blocked' => ['state' => 'no_disponible', 'label' => 'No disponible'],
    ];

    /**
     * Presentation CTA for a source kind: external manual sources point to
     * their authorized public page; internal/operator sources need none.
     * There is no automatic mechanism yet (external queries stay inactive),
     * so 'automatico' is never returned until an authorized connector exists.
     *
     * @return array{mecanismo:string,url:?string}
     */
    public static function ctaForSource(string $kind): array
    {
        if (!isset(self::SOURCES[$kind])) {
            throw new \InvalidArgumentException('Unknown source kind.');
        }
        $source = self::SOURCES[$kind];
        $human = in_array($source['mode'], ['manual_snapshot', 'manual_review'], true);
        return [
            'mecanismo' => $human ? 'humano' : 'ninguno',
            'url' => $human ? $source['url'] : null,
        ];
    }

    /**
     * Read-only presentation projection of one validated manifest for the
     * Product First surface. It shows states, labels and references; it
     * never recomputes scores, never emits placeholders as zero and never
     * authorizes commerce.
     *
     * @return array{identity:string,pareto_layer:int,priority_band:string,manifest_sha256:string,captured_on:string,operator_ref:string,dimensions:array<string,array>,commercial_authorization:string}
     */
    public static function project(array $validatedManifest): array
    {
        $digest = self::digest($validatedManifest);
        $sources = [];
        foreach ($validatedManifest['sources'] as $source) {
            $sources[$source['source_ref']] = $source;
        }
        // A reviewed dimension is only shown as "con evidencia" when the
        // evidence was reviewed as relevant to this product.
        $relevanceConfirmed = in_array($validatedManifest['relevance']['match'], ['exact', 'probable'], true);
        $dimensions = [];
        foreach (self::DIMENSIONS as $dimension) {
            $entry = $validatedManifest['dimensions'][$dimension];
            $state = self::UI_STATES[$entry['status']];
            if ($entry['status'] === 'reviewed' && !$relevanceConfirmed) {
                $state = ['state' => 'pendiente', 'label' => 'Pendiente de relevancia'];
            }
            $sourceLabels = [];
            $sourceDates = [];
            $cta = ['mecanismo' => 'ninguno', 'url' => null];
            foreach ($entry['evidence_refs'] as $ref) {
                $source = $sources[$ref] ?? null;
                if ($source === null) {
                    continue;
                }
                $sourceLabels[] = self::SOURCES[$source['kind']]['label'];
                $sourceDates[] = $source['captured_on'];
                $candidate = self::ctaForSource($source['kind']);
                // Prefer a source the operator can actually open: a human CTA
                // with a URL beats any CTA without one.
                if ($candidate['url'] !== null
                    && ($cta['url'] === null || $cta['mecanismo'] !== 'humano')
                ) {
                    $cta = $candidate;
                }
            }
            $dimensions[$dimension] = [
                'code' => $dimension,
                'label_es' => self::DIMENSION_LABELS[$dimension],
                'state' => $state['state'],
                'state_label' => $state['label'],
                'finding' => $entry['finding'],
                'source_labels' => array_values(array_unique($sourceLabels)),
                'source_dates' => array_values(array_unique($sourceDates)),
                'provenance_ref' => $digest,
                'cta' => $cta,
            ];
        }
        $binding = $validatedManifest['stage2_binding'];
        return [
            'identity' => $binding['identity'],
            'pareto_layer' => $binding['pareto_layer'],
            'priority_band' => self::priorityBand($binding['pareto_layer']),
            'manifest_sha256' => $digest,
            'captured_on' => $validatedManifest['captured_on'],
            'operator_ref' => $validatedManifest['operator_ref'],
            'dimensions' => $dimensions,
            // A valid manifest is not automatically sufficient research:
            // the UI shows whether the evidence was reviewed as relevant.
            'relevance' => $validatedManifest['relevance'],
            'commercial_authorization' => 'no',
        ];
    }

    /**
     * Read contract for the UI: turns a completed worksheet back into
     * validated manifests keyed by identity. Entries with no evidence are
     * reported as pending and entries that claim evidence but fail
     * validation are reported as rejected: nothing is dropped silently and
     * nothing is fabricated.
     *
     * ``$asOf`` is the reference date: an entry dated after it is rejected,
     * so this read path cannot bless future evidence.
     *
     * @return array{manifests:array<string,array>,pending:list<string>,rejected:list<string>}
     */
    public static function manifestsFromWorksheet(array $worksheet, string $asOf): array
    {
        if (!self::date($asOf)
            || ($worksheet['schema'] ?? null) !== self::WORKSHEET_SCHEMA
            || !self::date($worksheet['captured_on'] ?? null)
            || (string) $worksheet['captured_on'] > $asOf
            || !is_array($worksheet['entries'] ?? null)
            || !array_is_list($worksheet['entries'])
            || count($worksheet['entries']) > 10000
        ) {
            throw new \InvalidArgumentException('Invalid stage-3 worksheet.');
        }
        $rootCaptured = (string) ($worksheet['captured_on'] ?? '');
        $rootOperator = (string) ($worksheet['operator_ref'] ?? '');
        $manifests = [];
        $pending = [];
        $rejected = [];
        $classify = [];
        foreach ($worksheet['entries'] as $entry) {
            if (!is_array($entry)
                || !is_array($entry['stage2_binding'] ?? null)
                || !self::hash64($entry['stage2_binding']['identity'] ?? null)
            ) {
                throw new \InvalidArgumentException('Invalid stage-3 worksheet entry.');
            }
            $identity = (string) $entry['stage2_binding']['identity'];
            if (isset($classify[$identity])) {
                throw new \InvalidArgumentException('Duplicate identity in stage-3 worksheet.');
            }
            // The sheet's own header must match its entries (structural).
            $entryCaptured = $entry['captured_on'] ?? null;
            $entryOperator = $entry['operator_ref'] ?? null;
            if (!is_string($entryCaptured) || !is_string($entryOperator)
                || $entryCaptured !== $rootCaptured || $entryOperator !== $rootOperator
            ) {
                throw new \InvalidArgumentException('Worksheet header does not match its entries.');
            }
            if (!is_array($entry['dimensions'] ?? null)) {
                // A structurally broken entry is rejected visibly instead of
                // aborting the whole batch.
                $rejected[] = $identity;
                $classify[$identity] = 'rejected';
                continue;
            }
            $manifest = self::manifestFromEntry($entry, $asOf);
            if ($manifest !== null) {
                $manifests[$identity] = $manifest;
                $classify[$identity] = 'manifest';
                continue;
            }
            $claimsEvidence = ($entry['sources'] ?? []) !== []
                || (($entry['relevance']['match'] ?? 'unreviewed') !== 'unreviewed');
            foreach (self::DIMENSIONS as $dimension) {
                if (($entry['dimensions'][$dimension]['status'] ?? 'not_started') !== 'not_started') {
                    $claimsEvidence = true;
                }
            }
            if ($claimsEvidence) {
                $rejected[] = $identity;
                $classify[$identity] = 'rejected';
            } else {
                $pending[] = $identity;
                $classify[$identity] = 'pending';
            }
        }
        ksort($manifests, SORT_STRING);
        return ['manifests' => $manifests, 'pending' => $pending, 'rejected' => $rejected];
    }

    /**
     * Batch projection keyed by identity (no N+1 in the page). Each item
     * is validated first; an invalid manifest fails closed.
     *
     * @param list<array> $validatedManifests
     * @return array<string,array>
     */
    public static function projectBatch(array $validatedManifests): array
    {
        $out = [];
        foreach ($validatedManifests as $manifest) {
            $projection = self::project($manifest);
            $identity = $projection['identity'];
            if (isset($out[$identity])) {
                throw new \InvalidArgumentException('Duplicate identity in batch.');
            }
            $out[$identity] = $projection;
        }
        ksort($out, SORT_STRING);
        return $out;
    }

    /**
     * Builds a no-evidence worksheet from stage-2 queue rows. Each entry
     * carries the exact Stage-2 binding, its priority band and a blank
     * seven-dimension skeleton (not_started/unknown). It never invents
     * findings or sources: the operator fills them from manual captures.
     * Layer-1 rows are marked first priority; every other layer stays in
     * the worksheet (excluded is never true).
     *
     * @param list<array> $queueRows Rows as returned by CommercialStage2Store::listQueue()
     * @return array{schema:string,captured_on:string,operator_ref:string,entry_count:int,priority:array{pareto_1_first:int,remaining_candidate:int},entries:list<array>}
     */
    public static function worksheet(array $queueRows, string $capturedOn, string $operatorRef, ?int $layerFilter = null): array
    {
        if (!self::date($capturedOn) || !self::token($operatorRef, 128)
            || ($layerFilter !== null && $layerFilter < 1)
        ) {
            throw new \InvalidArgumentException('Invalid worksheet parameters.');
        }
        $entries = [];
        $seen = [];
        $unrankable = 0;
        foreach ($queueRows as $row) {
            if (!is_array($row)) {
                throw new \InvalidArgumentException('Invalid worksheet queue row.');
            }
            $layer = $row['pareto_layer'] ?? null;
            if ($layer === null) {
                // Unrankable rows are legitimate queue members (no Pareto
                // layer): skip and report them instead of aborting the export.
                ++$unrankable;
                continue;
            }
            $identity = is_string($row['identity'] ?? null) ? $row['identity'] : '';
            $prequal = is_string($row['prequal_evaluation_id'] ?? null) ? $row['prequal_evaluation_id'] : '';
            $population = is_string($row['population_sha256'] ?? null) ? $row['population_sha256'] : '';
            $config = is_string($row['stage2_config_sha256'] ?? null) ? $row['stage2_config_sha256'] : '';
            if (is_string($layer) && preg_match('/\A[1-9][0-9]*\z/D', $layer) === 1) {
                $layer = (int) $layer;
            }
            if (!self::hash64($identity) || !self::hash64($prequal)
                || !self::hash64($population) || !self::hash64($config)
                || !is_int($layer) || $layer < 1 || isset($seen[$identity])
                // A filtered worksheet must not claim a filter its rows
                // do not honour.
                || ($layerFilter !== null && $layer !== $layerFilter)
            ) {
                throw new \InvalidArgumentException('Invalid worksheet queue row.');
            }
            $seen[$identity] = true;
            $dimensions = [];
            foreach (self::DIMENSIONS as $dimension) {
                $dimensions[$dimension] = [
                    'status' => 'not_started',
                    'finding' => 'unknown',
                    'evidence_refs' => [],
                    'notes' => '',
                ];
            }
            $entries[] = [
                'stage2_binding' => [
                    'identity' => $identity,
                    'prequal_evaluation_id' => $prequal,
                    'population_sha256' => $population,
                    'stage2_config_sha256' => $config,
                    'pareto_layer' => $layer,
                ],
                'priority_band' => self::priorityBand($layer),
                'captured_on' => $capturedOn,
                'operator_ref' => trim($operatorRef),
                'sources' => [],
                'dimensions' => $dimensions,
                'relevance' => ['match' => 'unreviewed', 'reviewed_by' => null, 'reviewed_on' => null],
            ];
        }
        $first = count(array_filter($entries, static fn(array $e): bool => $e['priority_band'] === 'pareto_1_first'));
        return [
            'schema' => self::WORKSHEET_SCHEMA,
            'captured_on' => $capturedOn,
            'operator_ref' => trim($operatorRef),
            // A filtered export is recorded so the sheet never looks like
            // full coverage when it is not.
            'queue_filter' => $layerFilter === null ? null : ['pareto_layer' => $layerFilter],
            'entry_count' => count($entries),
            'unrankable_skipped' => $unrankable,
            'priority' => [
                'pareto_1_first' => $first,
                'remaining_candidate' => count($entries) - $first,
            ],
            'entries' => $entries,
        ];
    }

    /**
     * Deterministic manifest identifier from the binding, date and operator.
     * It names the review; it is not a signature or an authentication of
     * the operator or the sources.
     */
    public static function suggestManifestId(array $stage2Binding, string $capturedOn, string $operatorRef): string
    {
        return hash('sha256', self::canonicalJson([
            'binding' => $stage2Binding,
            'captured_on' => $capturedOn,
            'operator_ref' => $operatorRef,
        ]));
    }

    /**
     * Assembles a full manifest from a completed worksheet entry (the
     * operator adds sources and dimension findings). Returns the validated
     * manifest (same shape as validate()) or null. Manifest flags are
     * always false: this contract never authorizes commerce.
     */
    public static function manifestFromEntry(array $entry, ?string $asOf = null): ?array
    {
        $binding = $entry['stage2_binding'] ?? null;
        $capturedOn = $entry['captured_on'] ?? null;
        $operatorRef = $entry['operator_ref'] ?? null;
        if (!is_array($binding) || !is_string($capturedOn) || !is_string($operatorRef)) {
            return null;
        }
        // The caller's reference date bounds the entry: future evidence is
        // never assembled into a manifest.
        if ($asOf !== null && (!self::date($asOf) || $capturedOn > $asOf)) {
            return null;
        }
        try {
            $manifestId = self::suggestManifestId($binding, $capturedOn, $operatorRef);
        } catch (\JsonException) {
            return null;
        }
        $validated = self::validate([
            'schema' => self::SCHEMA,
            'manifest_id' => $manifestId,
            'stage2_binding' => $binding,
            'captured_on' => $capturedOn,
            'operator_ref' => $operatorRef,
            'sources' => $entry['sources'] ?? null,
            'dimensions' => $entry['dimensions'] ?? null,
            'relevance' => $entry['relevance']
                ?? ['match' => 'unreviewed', 'reviewed_by' => null, 'reviewed_on' => null],
            'automated_queries' => false,
            'commercial_authorized' => false,
            'dispatch_authorized' => false,
            'publication_authorized' => false,
        ], $capturedOn);
        if ($validated === null) {
            return null;
        }
        // A blank template is not reviewed evidence: require at least one
        // bound source or one reviewed dimension before emitting a manifest.
        $reviewed = false;
        foreach ($validated['dimensions'] as $dimension) {
            if ($dimension['status'] === 'reviewed') {
                $reviewed = true;
                break;
            }
        }
        if ($validated['sources'] === [] && !$reviewed) {
            return null;
        }
        return $validated;
    }

    private static function sources(mixed $value, string $asOf): ?array
    {
        if (!is_array($value) || !array_is_list($value) || count($value) > 20) {
            return null;
        }
        $out = [];
        $seen = [];
        foreach ($value as $source) {
            if (!is_array($source) || !self::exactKeys($source, [
                'kind', 'source_ref', 'raw_sha256', 'captured_on',
                'query_ref', 'geo', 'window_start', 'window_end',
            ]) || !is_string($source['kind'] ?? null)
                || !array_key_exists($source['kind'], self::SOURCES)
                || !self::token($source['source_ref'] ?? null, 160)
                || !self::hash64($source['raw_sha256'] ?? null)
                || !self::date($source['captured_on'] ?? null)
                || (string) $source['captured_on'] > $asOf
        ) {
            return null;
        }
        $kind = $source['kind'];
        // Evidence refs resolve by source_ref alone, so a ref must be
        // unique across ALL source kinds (case-insensitive).
        $key = strtolower((string) $source['source_ref']);
        if (isset($seen[$key])) {
            return null;
        }
        $seen[$key] = true;
        $queryRef = $source['query_ref'];
        $geo = $source['geo'];
        $start = $source['window_start'];
        $end = $source['window_end'];
        if ($queryRef !== null && !self::token($queryRef, 160)) {
            return null;
        }
        if ($geo !== null && !self::token($geo, 32)) {
            return null;
        }
        if ($start !== null && !self::date($start)) {
            return null;
        }
        if ($end !== null && !self::date($end)) {
            return null;
        }
        if ($start !== null && $end !== null && (string) $start > (string) $end) {
            return null;
        }
        // A sampled window cannot end after the artifact was captured.
        if (($start !== null && (string) $start > (string) $source['captured_on'])
            || ($end !== null && (string) $end > (string) $source['captured_on'])
        ) {
            return null;
        }
        if (in_array($kind, ['google_trends_ui', 'meta_ads_library', 'tiktok_creative_center', 'mercado_libre_web'], true)
            && $queryRef === null
        ) {
            return null;
        }
        $out[] = [
            'kind' => $kind,
            'source_ref' => trim((string) $source['source_ref']),
            'raw_sha256' => strtolower((string) $source['raw_sha256']),
            'captured_on' => $source['captured_on'],
            'query_ref' => $queryRef === null ? null : trim((string) $queryRef),
            'geo' => $geo === null ? null : trim((string) $geo),
            'window_start' => $start,
            'window_end' => $end,
        ];
        }
        return $out;
    }

    private static function dimensions(mixed $value, array $sources): ?array
    {
        if (!is_array($value) || !self::exactKeys($value, self::DIMENSIONS)) {
            return null;
        }
        $sourceRefs = [];
        $sourceKinds = [];
        foreach ($sources as $source) {
            // String keys: PHP would turn a numeric reference key into int
            // and validate() would stop accepting its own output.
            $sourceRefs[(string) $source['source_ref']] = true;
            $sourceKinds[(string) $source['source_ref']] = $source['kind'];
        }
        $out = [];
        foreach (self::DIMENSIONS as $dimension) {
            $entry = $value[$dimension];
            if (!is_array($entry) || !self::exactKeys($entry, [
                'status', 'finding', 'evidence_refs', 'notes',
            ]) || !in_array($entry['status'] ?? null, self::STATUSES, true)
                || !is_string($entry['finding'] ?? null)
                || !in_array($entry['finding'], self::FINDINGS[$dimension], true)
                || !is_array($entry['evidence_refs']) || !array_is_list($entry['evidence_refs'])
                || count($entry['evidence_refs']) > 20
                || !self::notes($entry['notes'] ?? null)
            ) {
                return null;
            }
            $refs = [];
            $refList = [];
            foreach ($entry['evidence_refs'] as $ref) {
                if (!is_string($ref) || !self::token($ref, 160) || !isset($sourceRefs[$ref]) || isset($refs[$ref])) {
                    return null;
                }
                $refs[$ref] = true;
                $refList[] = $ref;
            }
            if ($entry['status'] === 'reviewed' && $refList === []) {
                return null;
            }
            if ($entry['status'] === 'not_started' && ($refList !== [] || $entry['finding'] !== 'unknown')) {
                return null;
            }
            // A reviewed external dimension cannot rest only on internal
            // sources: the stored catalog and an operator note do not
            // evidence external demand or competition.
            if ($entry['status'] === 'reviewed'
                && in_array($dimension, ['demand', 'trends', 'competition', 'ad_saturation', 'seasonality'], true)
            ) {
                $external = false;
                foreach ($refList as $ref) {
                    if (!in_array($sourceKinds[$ref], ['stored_catalog', 'operator_review'], true)) {
                        $external = true;
                        break;
                    }
                }
                if (!$external) {
                    return null;
                }
            }
            $out[$dimension] = [
                'status' => $entry['status'],
                'finding' => $entry['finding'],
                // String list: array_keys() would cast numeric refs to int.
                'evidence_refs' => array_map('strval', array_keys($refs)),
                'notes' => trim($entry['notes']),
            ];
        }
        return $out;
    }

    /**
     * Reviewed equivalence of the captured evidence to this exact product.
     * 'unreviewed' is the honest default and carries no reviewer; any other
     * match requires the reviewer and a review date not after the capture.
     */
    private static function relevance(mixed $value, string $capturedOn, array $sources): ?array
    {
        if (!is_array($value) || !self::exactKeys($value, ['match', 'reviewed_by', 'reviewed_on'])
            || !is_string($value['match'] ?? null)
            || !in_array($value['match'], ['unreviewed', 'exact', 'probable', 'unrelated'], true)
        ) {
            return null;
        }
        if ($value['match'] === 'unreviewed') {
            if ($value['reviewed_by'] !== null || $value['reviewed_on'] !== null) {
                return null;
            }
            return ['match' => 'unreviewed', 'reviewed_by' => null, 'reviewed_on' => null];
        }
        if (!self::token($value['reviewed_by'] ?? null, 128)
            || !self::date($value['reviewed_on'] ?? null)
            || (string) $value['reviewed_on'] > $capturedOn
        ) {
            return null;
        }
        // A review cannot predate the artifacts it claims to have reviewed.
        foreach ($sources as $source) {
            if ((string) $value['reviewed_on'] < (string) $source['captured_on']) {
                return null;
            }
        }
        return [
            'match' => $value['match'],
            'reviewed_by' => trim((string) $value['reviewed_by']),
            'reviewed_on' => $value['reviewed_on'],
        ];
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

    private static function token(mixed $value, int $max): bool
    {
        return is_string($value) && $value !== '' && strlen($value) <= $max
            && preg_match('/\A[A-Za-z0-9._:-]+\z/D', $value) === 1;
    }

    private static function date(mixed $value): bool
    {
        if (!is_string($value) || preg_match('/\A\d{4}-\d{2}-\d{2}\z/D', $value) !== 1) {
            return false;
        }
        [$year, $month, $day] = array_map('intval', explode('-', $value));
        return checkdate($month, $day, $year);
    }

    private static function notes(mixed $value): bool
    {
        // Valid UTF-8 is required: the digest encodes with JSON_THROW_ON_ERROR
        // and an invalid byte would make a validated manifest unhashable.
        return is_string($value) && strlen($value) <= 2000
            && preg_match('//u', $value) === 1
            && preg_match('/[\x00-\x1F\x7F]/', $value) !== 1;
    }

    private static function canonicalJson(array $value): string
    {
        $normalize = static function (mixed $item) use (&$normalize): mixed {
            if (!is_array($item)) {
                return $item;
            }
            if (array_is_list($item)) {
                return array_map($normalize, $item);
            }
            $keys = array_keys($item);
            sort($keys, SORT_STRING);
            $out = [];
            foreach ($keys as $key) {
                $out[$key] = $normalize($item[$key]);
            }
            return $out;
        };
        $json = json_encode($normalize($value), JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR);
        return is_string($json) ? $json : '';
    }
}

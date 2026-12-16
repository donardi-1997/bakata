<?php
declare(strict_types=1);
namespace Bakata\Core\Intelligence;

/**
 * Pure stage-2 Bakatá Opportunity Score (BOS) triple + stratified Pareto
 * layers + deterministic queue (no persistence, no UI, no wiring, no
 * clock/network: the caller supplies $asOf and the population).
 *
 * Methodology authority: INTELLIGENCE-PRODUCT-SELECTION-METHODOLOGY.md
 * §5 pipeline, §6 Pareto, §7 BOS. This class never overrides a Stage-1
 * gate: G0 is a passthrough of the caller-supplied per-row
 * 'stage1_status' ('apto' => eligible). BOS indexes are computed for
 * reporting on every row given; ranking (queueOrder) is the caller's
 * decision over G0 survivors.
 *
 * Population contract: compute() and paretoLayers() take rows AS GIVEN.
 * The caller supplies the latest observation per identity in the snapshot
 * (Stage-1 normalized shape: identity, external_id, sku, title,
 * display_price, suggested_price, display_stock, categories|category,
 * warehouse, store, observed_ts|observed_at). Percentiles and counts are
 * relative to exactly this population; basis N is reported per component.
 * A Stage-1 evaluate() record alone lacks prices/title/stock and must be
 * merged with its normalized row by the caller.
 *
 * --- Percentiles ------------------------------------------------------------
 * Midrank PR(x) = 100 * (#{j: xj < x} + 0.5*#{j: xj = x}) / N_valid (§7.2).
 * PR_inv(x) = PR(-x). Internal component values are exact (rational
 * midranks / exact fractions evaluated as PHP floats); floats appear only
 * in presented outputs, rounded half-up to 2dp (percentiles/indexes) or
 * 6dp (raw ratios / mean-idf). Indexes are means of the EXACT component
 * values, rounded only at output, so displayed components may differ from
 * the displayed index by 0.01 in rare half-way cases. percentileRank()
 * is the public presentation form (rounded floats, aligned to input
 * order; input need not be pre-sorted, entries must be int|float|null —
 * non-finite/non-numeric entries count as missing).
 *
 * --- Components (§7.3-7.4) ---------------------------------------------------
 * O1 PR(display_stock)              [stock null or <0 -> missing]
 * O2 PR(spread ratio)               [(suggested-display)/suggested if
 *                                    suggested > 0 and display >= 0 present,
 *                                    signed, unclipped; else missing]
 * O3 PR_inv(crowding count)         [rows sharing (store, normalized
 *                                    category); category missing -> missing]
 * O4 PR(mean-idf of title tokens)   [tokenizer below; no tokens -> missing]
 * C1 PR_inv(age_days)               [floor((asOf-observed_ts)/86400); an
 *                                    explicit int 'age_days' on the row wins]
 * C2 100*present/7                  [absolute; present over sku, title,
 *                                    display_price, suggested_price,
 *                                    display_stock (0 counts present),
 *                                    category, warehouse]
 * C3 % applicable coherence checks  [absolute; (a) suggested>=display if
 *                                    both present, (b) warehouse label seen
 *                                    >=2x in store if warehouse present,
 *                                    (c) category seen >=2x in store if
 *                                    category present; no applicable check
 *                                    -> missing]
 * C4 100/(1+dup)                    [absolute; dup=(sku_group-1)+
 *                                    (title_group-1) within store, empty
 *                                    sku/title keys excluded (0 contribution)]
 * R2 PR_inv(warehouse count)        [count within store; missing warehouse
 *                                    counts as 0, always defined]
 * R3 PR(display_price)              [price present and >= 0]
 * R1 is NOT_MEASURABLE in v1 (no outcomes data) and is not a component.
 *
 * Indexes: equal weights within O/C/R over the INCLUDED components;
 * all-components-or-null after exclusions (any included component missing
 * -> index null with reason 'missing_component:<CODE>'). NON_INFORMATIVE
 * rule (resolved ambiguity): a PERCENTILE component whose valid raw
 * values are all equal (including N_valid = 1) is excluded for the whole
 * snapshot, weights renormalise over the remainder, and the exclusion is
 * recorded in the manifest. Absolute components (C2/C3/C4) are never
 * excluded for zero variance: an all-100 completeness is real evidence,
 * not an arbitrary 50. All percentile components excluded -> index null
 * with reason 'non_informative_all_components'.
 *
 * Tokenizer (pinned): title is mb-casefolded, unicode letter/number
 * sequences ([\p{L}\p{N}]+) of mb-length >= 3 are tokens, taken distinct
 * per row. idf(token) = ln((N+1)/(df+1)) + 1 with N = population size and
 * df = rows containing the token. O4 raw = mean idf over distinct tokens.
 *
 * Category normalization (pinned): each category label is trimmed,
 * internal whitespace collapsed to single spaces, mb-casefolded; the
 * stratum is the labels joined with ',' (so spacing variants of the same
 * combined label collapse to one stratum). Missing (empty after
 * normalization) never forms a stratum: O3/Pareto treat it as missing.
 *
 * --- Gates ---------------------------------------------------------------------
 * G0: bool passthrough. 'stage1_status' === 'apto' => true; a bool
 * 'stage1_eligible' is honoured only when stage1_status is absent;
 * anything else (incl. missing) => false. BOS never derives G0 itself.
 * G1: only if config 'confidence_floor' (alias 'F_C') is a finite number
 * in 0..100 (int|float). C null or C < floor => 'fail', else 'pass'.
 * G2: only if config 'risk_ceiling' (alias 'F_R') is valid likewise.
 * R null => 'fail' (a ceiling cannot be verified without R; resolved
 * ambiguity — risk triggers review, never silent pass); R > ceiling =>
 * 'fail'; else 'pass'. Without a configured floor/ceiling the gate is
 * 'not_configured'. Gate comparisons use the ROUNDED reported indexes.
 *
 * --- Pareto (§6) ---------------------------------------------------------------
 * Objectives (higher better, existing fields only): amount =
 * suggested-display (int COP), ratio = amount/suggested (suggested > 0),
 * stock = display_stock. Stratum = normalized category string above.
 * Two tracks that never dominate each other: stock-known {amount, ratio,
 * stock} and stock-unknown {amount, ratio} (stock null or <0 -> unknown
 * track; never imputed). Unrankable (layer null): missing/empty stratum,
 * suggested missing or <= 0, or display missing/<0.
 * Algorithm (correct, honest complexity): per stratum/track, rows are
 * sorted by objectives desc lexicographically; a single pass assigns
 * layer = 1 + max(layer of earlier dominators). Correct because a strict
 * dominator is always lexicographically greater, hence earlier; equal
 * vectors dominate nothing and share a layer. Complexity is O(n^2) worst
 * case per stratum/track with cheap early comparisons (domination needs
 * amount >= first, and amounts are non-increasing in processing order).
 * At the observed largest stratum (~1221 rows) that is ~0.75M comparisons;
 * the 2000-row synthetic timing test must stay well under 5s.
 * paretoLayers() returns:
 *   ['layers' => list<entry> in deterministic (stratum, track, sku,
 *      external_id, identity) order, 'by_identity' => map,
 *      'manifest' => ['total','rankable','unrankable','strata' =>
 *      [stratum => [track => ['rankable','unrankable','layers' =>
 *      [layer=>count],'frontier_size']]]]]
 * entry = ['identity','external_id','sku','store','stratum','track',
 *   'layer' => ?int, 'dominated' => bool (layer > 1), 'reason' => ?string,
 *   'objectives' => ['amount'=>?int,'ratio'=>?float(6dp),'stock'=>?int]]
 *
 * --- compute() return ---------------------------------------------------------
 * ['as_of'=>int,'population'=>int,'manifest'=>[...],'rows'=>list<row>]
 * manifest = ['version','as_of','population','basis_n'=>[comp=>int],
 *   'non_informative'=>list<comp>, 'included_components'=>['O'=>list,
 *   'C'=>list,'R'=>list], 'weighting'=>'equal_among_included',
 *   'gates_configured'=>['G1'=>bool,'G2'=>bool],
 *   'gate_config'=>['confidence_floor'=>?float,'risk_ceiling'=>?float]]
 * row = ['identity','external_id','store','sku','stage1_status',
 *   'stage1_eligible'=>bool,'gates'=>['G0'=>bool,'G1'=>string,'G2'=>string],
 *   'indexes'=>['O'=>?float,'C'=>?float,'R'=>?float], 'O','C','R' (aliases),
 *   'index_reasons'=>['O'=>?string,...],
 *   'components'=>[CODE => ['raw'=>mixed,'score'=>?float,
 *     'percentile'=>?float (PR components only, else null),'basis_n'=>int,
 *     'included'=>bool,'reason'=>?string ('missing'|'non_informative'),
 *     'detail'=>array]], 'status_detail'=>['primary_class'=>?string
 *     ('stage1_ineligible'|'insufficient_evidence'|'high_risk_review'|
 *      'incomplete_components'|null, in that precedence),
 *     'missing_components'=>list,'non_informative_components'=>list],
 *   'raw'=>['title','display_price','suggested_price','display_stock',
 *     'categories','category_stratum','stratum','warehouse','observed_ts',
 *     'age_days']]
 * Raw presentation per component: O1 stock int, O2 ratio float6, O3 count
 * int, O4 mean-idf float6, C1 age_days int, C2 present count int, C3
 * passed/applicable fraction float6, C4 dup int, R2 warehouse count int,
 * R3 display_price int.
 *
 * --- Queue / summary ------------------------------------------------------------
 * queueOrder(scoredRows): NO filtering and NO G0 re-sort (resolved
 * ambiguity: the caller filters G0; the sort keys are exactly layer asc
 * nulls-last, O desc nulls-last, C desc nulls-last, R asc nulls-last,
 * store asc, external_id asc, with identity asc as final tie-break so a
 * shuffled input yields byte-identical output). Layer is read from
 * 'pareto_layer'|'layer'|'pareto'['layer']; indexes from 'indexes' or
 * top-level 'O'/'C'/'R'. Returns ['ordered_identities'=>list,
 * 'rows'=>list in queue order].
 * withParetoLayers(scoredRows, paretoResult): attaches 'pareto' entry,
 * 'pareto_layer','pareto_stratum','pareto_track','pareto_dominated' plus
 * 'layer'/'stratum' aliases by identity (paretoResult = paretoLayers()
 * output, or its 'layers' list).
 * summarize(records): exactly ['total'=>int,'gates'=>['G1_fail'=>int,
 * 'G2_fail'=>int],'layers'=>[stratum=>[layer=>count]],'index_availability'
 * =>['O'=>int,'C'=>int,'R'=>int]]. Only rows with an int layer >= 1 enter
 * 'layers' (unrankable rows are excluded, never bucketed).
 */
final class OpportunityScore
{
    public const VERSION = 'bos-1.0.0';

    private const O_COMPONENTS = ['O1', 'O2', 'O3', 'O4'];
    private const C_COMPONENTS = ['C1', 'C2', 'C3', 'C4'];
    private const R_COMPONENTS = ['R2', 'R3'];
    private const ALL_COMPONENTS = [
        'O1', 'O2', 'O3', 'O4', 'C1', 'C2', 'C3', 'C4', 'R2', 'R3',
    ];
    private const PERCENTILE_COMPONENTS = ['O1', 'O2', 'O3', 'O4', 'C1', 'R2', 'R3'];

    // --- percentiles ---------------------------------------------------------

    /**
     * Midrank percentiles aligned to input order, rounded half-up 2dp.
     * @param array<int,mixed> $values int|float|null entries (any order).
     * @return array<int,float|null>
     */
    public static function percentileRank(array $values): array
    {
        $exact = self::percentileExactAligned(self::numericValues($values));
        $out = [];
        foreach ($exact['scores'] as $i => $score) {
            $out[$i] = $score === null ? null : self::roundHalfUp($score, 2);
        }
        return $out;
    }

    /** PR of the negated raw values. @return array<int,float|null> */
    public static function percentileRankInverted(array $values): array
    {
        $negated = [];
        foreach (self::numericValues($values) as $value) {
            $negated[] = $value === null ? null : -$value;
        }
        return self::percentileRank($negated);
    }

    /** Alias kept for callers that use the shorter name. */
    public static function percentileRankInv(array $values): array
    {
        return self::percentileRankInverted($values);
    }

    // --- tokenizer / normalization --------------------------------------------

    /**
     * Distinct title tokens in order of first appearance: mb-casefold,
     * unicode alnum sequences, mb-length >= 3.
     * @return list<string>
     */
    public static function tokenizeTitle(string $title): array
    {
        $folded = self::mbLower(trim($title));
        if ($folded === '') {
            return [];
        }
        if (preg_match_all('/[\p{L}\p{N}]+/u', $folded, $matches) === false) {
            // Invalid UTF-8: no tokens are honestly extractable.
            return [];
        }
        $out = [];
        foreach ($matches[0] as $token) {
            if (self::mbLen($token) >= 3 && !in_array($token, $out, true)) {
                $out[] = $token;
            }
        }
        return $out;
    }

    /** Trim, collapse internal whitespace to single spaces, mb-casefold. */
    public static function normalizeCategoryString(string $value): string
    {
        $collapsed = preg_replace('/\s+/u', ' ', trim($value));
        if (!is_string($collapsed)) {
            $collapsed = trim($value);
        }
        return self::mbLower($collapsed);
    }

    // --- compute ---------------------------------------------------------------

    public static function compute(array $normalizedRows, int $asOf, array $config = []): array
    {
        $parsed = [];
        foreach ($normalizedRows as $row) {
            $parsed[] = self::parseRow(is_array($row) ? $row : [], $asOf);
        }
        $population = count($parsed);

        // Population counts.
        $warehouseCounts = []; // store \0 warehouse => count
        $categoryCounts = [];  // store \0 stratum => count
        $skuGroups = [];       // store \0 sku => count
        $titleGroups = [];     // store \0 title => count
        $tokenDf = [];         // token => rows containing it
        foreach ($parsed as $index => $p) {
            if ($p['warehouse'] !== null) {
                $key = $p['store'] . "\x00" . $p['warehouse'];
                $warehouseCounts[$key] = ($warehouseCounts[$key] ?? 0) + 1;
            }
            if ($p['stratum'] !== '') {
                $key = $p['store'] . "\x00" . $p['stratum'];
                $categoryCounts[$key] = ($categoryCounts[$key] ?? 0) + 1;
            }
            if ($p['sku'] !== null) {
                $key = $p['store'] . "\x00" . $p['sku'];
                $skuGroups[$key] = ($skuGroups[$key] ?? 0) + 1;
            }
            if ($p['title'] !== '') {
                $key = $p['store'] . "\x00" . $p['title'];
                $titleGroups[$key] = ($titleGroups[$key] ?? 0) + 1;
            }
            $tokens = self::tokenizeTitle($p['title']);
            $parsed[$index]['tokens'] = $tokens;
            foreach ($tokens as $token) {
                $tokenDf[$token] = ($tokenDf[$token] ?? 0) + 1;
            }
        }

        // Raw component values, aligned to input order.
        $raws = [];
        $c3ApplicableRows = 0;
        foreach ($parsed as $p) {
            $store = $p['store'];

            $stock = ($p['display_stock'] !== null && $p['display_stock'] >= 0)
                ? $p['display_stock'] : null;

            $ratio = null;
            if ($p['suggested_price'] !== null && $p['suggested_price'] > 0
                && $p['display_price'] !== null && $p['display_price'] >= 0
            ) {
                $ratio = (float) ($p['suggested_price'] - $p['display_price']) / (float) $p['suggested_price'];
            }

            $crowding = null;
            if ($p['stratum'] !== '') {
                $crowding = $categoryCounts[$store . "\x00" . $p['stratum']] ?? 0;
            }

            $meanIdf = null;
            if ($p['tokens'] !== []) {
                $sum = 0.0;
                foreach ($p['tokens'] as $token) {
                    $df = $tokenDf[$token] ?? 0;
                    $sum += log(((float) $population + 1.0) / ((float) $df + 1.0)) + 1.0;
                }
                $meanIdf = $sum / (float) count($p['tokens']);
            }

            $ageDays = $p['age_days'];

            $presentFields = [
                'sku' => $p['sku'] !== null,
                'title' => $p['title'] !== '',
                'display_price' => $p['display_price'] !== null,
                'suggested_price' => $p['suggested_price'] !== null,
                'display_stock' => $p['display_stock'] !== null,
                'category' => $p['categories'] !== [],
                'warehouse' => $p['warehouse'] !== null,
            ];
            $presentCount = 0;
            $missingFields = [];
            foreach ($presentFields as $field => $isPresent) {
                if ($isPresent) {
                    ++$presentCount;
                } else {
                    $missingFields[] = $field;
                }
            }

            $checkA = null;
            if ($p['display_price'] !== null && $p['suggested_price'] !== null) {
                $checkA = $p['suggested_price'] >= $p['display_price'];
            }
            $checkB = null;
            $warehouseCount = 0;
            if ($p['warehouse'] !== null) {
                $warehouseCount = $warehouseCounts[$store . "\x00" . $p['warehouse']] ?? 0;
                $checkB = $warehouseCount >= 2;
            }
            $checkC = null;
            if ($p['stratum'] !== '') {
                $checkC = $crowding !== null && $crowding >= 2;
            }
            $applicable = 0;
            $passed = 0;
            foreach ([$checkA, $checkB, $checkC] as $check) {
                if ($check !== null) {
                    ++$applicable;
                    if ($check) {
                        ++$passed;
                    }
                }
            }
            if ($applicable > 0) {
                ++$c3ApplicableRows;
            }

            $skuGroup = $p['sku'] !== null ? ($skuGroups[$store . "\x00" . $p['sku']] ?? 0) : null;
            $titleGroup = $p['title'] !== '' ? ($titleGroups[$store . "\x00" . $p['title']] ?? 0) : null;
            $dup = ($skuGroup !== null ? $skuGroup - 1 : 0) + ($titleGroup !== null ? $titleGroup - 1 : 0);

            $warehouseCountForR2 = $p['warehouse'] !== null ? $warehouseCount : 0;
            $priceForR3 = ($p['display_price'] !== null && $p['display_price'] >= 0)
                ? $p['display_price'] : null;

            $raws[] = [
                'O1' => $stock,
                'O2' => $ratio,
                'O3' => $crowding,
                'O4' => $meanIdf,
                'C1' => $ageDays,
                'C2' => $presentCount,
                'C3' => $applicable > 0 ? ['passed' => $passed, 'applicable' => $applicable] : null,
                'C4' => $dup,
                'R2' => $warehouseCountForR2,
                'R3' => $priceForR3,
                '_detail' => [
                    'O2' => ['amount' => ($p['suggested_price'] !== null && $p['display_price'] !== null)
                        ? $p['suggested_price'] - $p['display_price'] : null],
                    'O3' => ['store' => $store],
                    'O4' => ['tokens' => $p['tokens'], 'token_count' => count($p['tokens'])],
                    'C1' => ['observed_ts' => $p['observed_ts']],
                    'C2' => ['present' => $presentCount, 'missing_fields' => $missingFields],
                    'C3' => [
                        'passed' => $passed,
                        'applicable' => $applicable,
                        'checks' => ['suggested_ge_display' => $checkA, 'warehouse_seen_twice' => $checkB, 'category_seen_twice' => $checkC],
                    ],
                    'C4' => ['dup' => $dup, 'sku_group' => $skuGroup, 'title_group' => $titleGroup],
                    'R2' => ['warehouse_count' => $warehouseCountForR2],
                ],
            ];
        }

        // Exact percentile scores per PR component (+ inversion).
        $pr = static function (string $component, bool $invert) use ($raws): array {
            $values = [];
            foreach ($raws as $raw) {
                $value = $raw[$component];
                if ($value === null) {
                    $values[] = null;
                } else {
                    $values[] = $invert ? -$value : $value;
                }
            }
            return self::percentileExactAligned($values);
        };
        $prO1 = $pr('O1', false);
        $prO2 = $pr('O2', false);
        $prO3 = $pr('O3', true);
        $prO4 = $pr('O4', false);
        $prC1 = $pr('C1', true);
        $prR2 = $pr('R2', true);
        $prR3 = $pr('R3', false);

        // NON_INFORMATIVE: percentile components with a single distinct
        // valid value (basis >= 1) are excluded snapshot-wide.
        $prByComponent = [
            'O1' => $prO1, 'O2' => $prO2, 'O3' => $prO3, 'O4' => $prO4,
            'C1' => $prC1, 'R2' => $prR2, 'R3' => $prR3,
        ];
        $nonInformative = [];
        foreach (self::PERCENTILE_COMPONENTS as $component) {
            if ($prByComponent[$component]['basis'] >= 1 && $prByComponent[$component]['zero_variance']) {
                $nonInformative[] = $component;
            }
        }
        $included = [];
        foreach (self::ALL_COMPONENTS as $component) {
            $included[$component] = !in_array($component, $nonInformative, true);
        }
        $basisN = [
            'O1' => $prO1['basis'], 'O2' => $prO2['basis'], 'O3' => $prO3['basis'],
            'O4' => $prO4['basis'], 'C1' => $prC1['basis'],
            'C2' => $population, 'C3' => $c3ApplicableRows, 'C4' => $population,
            'R2' => $prR2['basis'], 'R3' => $prR3['basis'],
        ];

        [$floorC, $ceilingR] = self::gateConfig($config);

        $rowsOut = [];
        foreach ($parsed as $i => $p) {
            $raw = $raws[$i];
            $exactScores = [
                'O1' => $prO1['scores'][$i],
                'O2' => $prO2['scores'][$i],
                'O3' => $prO3['scores'][$i],
                'O4' => $prO4['scores'][$i],
                'C1' => $prC1['scores'][$i],
                'C2' => 100.0 * (float) $raw['C2'] / 7.0,
                'C3' => $raw['C3'] === null ? null
                    : 100.0 * (float) $raw['C3']['passed'] / (float) $raw['C3']['applicable'],
                'C4' => 100.0 / (1.0 + (float) $raw['C4']),
                'R2' => $prR2['scores'][$i],
                'R3' => $prR3['scores'][$i],
            ];
            $rawPresentation = [
                'O1' => $raw['O1'],
                'O2' => $raw['O2'] === null ? null : self::roundHalfUp($raw['O2'], 6),
                'O3' => $raw['O3'],
                'O4' => $raw['O4'] === null ? null : self::roundHalfUp($raw['O4'], 6),
                'C1' => $raw['C1'],
                'C2' => $raw['C2'],
                'C3' => $raw['C3'] === null ? null
                    : self::roundHalfUp((float) $raw['C3']['passed'] / (float) $raw['C3']['applicable'], 6),
                'C4' => $raw['C4'],
                'R2' => $raw['R2'],
                'R3' => $raw['R3'],
            ];

            $componentsOut = [];
            foreach (self::ALL_COMPONENTS as $component) {
                $isPercentile = in_array($component, self::PERCENTILE_COMPONENTS, true);
                $scoreOut = $exactScores[$component] === null
                    ? null : self::roundHalfUp($exactScores[$component], 2);
                $componentsOut[$component] = [
                    'raw' => $rawPresentation[$component],
                    'score' => $scoreOut,
                    'percentile' => $isPercentile ? $scoreOut : null,
                    'basis_n' => $basisN[$component],
                    'included' => $included[$component],
                    'reason' => !$included[$component] ? 'non_informative'
                        : ($exactScores[$component] === null ? 'missing' : null),
                    'detail' => $raw['_detail'][$component] ?? [],
                ];
            }

            $indexesExact = [];
            $indexReasons = [];
            foreach (['O' => self::O_COMPONENTS, 'C' => self::C_COMPONENTS, 'R' => self::R_COMPONENTS] as $index => $components) {
                $includedComponents = [];
                foreach ($components as $component) {
                    if ($included[$component]) {
                        $includedComponents[] = $component;
                    }
                }
                if ($includedComponents === []) {
                    $indexesExact[$index] = null;
                    $indexReasons[$index] = 'non_informative_all_components';
                    continue;
                }
                $missingComponent = null;
                $sum = 0.0;
                foreach ($includedComponents as $component) {
                    if ($exactScores[$component] === null) {
                        $missingComponent = $component;
                        break;
                    }
                    $sum += $exactScores[$component];
                }
                if ($missingComponent !== null) {
                    $indexesExact[$index] = null;
                    $indexReasons[$index] = 'missing_component:' . $missingComponent;
                } else {
                    $indexesExact[$index] = $sum / (float) count($includedComponents);
                    $indexReasons[$index] = null;
                }
            }
            $indexes = [];
            foreach (['O', 'C', 'R'] as $index) {
                $indexes[$index] = $indexesExact[$index] === null
                    ? null : self::roundHalfUp($indexesExact[$index], 2);
            }

            $g0 = self::g0Eligible($p);
            $g1 = 'not_configured';
            if ($floorC !== null) {
                $g1 = ($indexes['C'] === null || $indexes['C'] < $floorC) ? 'fail' : 'pass';
            }
            $g2 = 'not_configured';
            if ($ceilingR !== null) {
                $g2 = ($indexes['R'] === null || $indexes['R'] > $ceilingR) ? 'fail' : 'pass';
            }

            $missingComponents = [];
            foreach (self::ALL_COMPONENTS as $component) {
                if ($included[$component] && $exactScores[$component] === null) {
                    $missingComponents[] = $component;
                }
            }
            $primaryClass = null;
            if (!$g0) {
                $primaryClass = 'stage1_ineligible';
            } elseif ($g1 === 'fail') {
                $primaryClass = 'insufficient_evidence';
            } elseif ($g2 === 'fail') {
                $primaryClass = 'high_risk_review';
            } elseif ($indexReasons['O'] !== null || $indexReasons['C'] !== null || $indexReasons['R'] !== null) {
                $primaryClass = 'incomplete_components';
            }

            $rowsOut[] = [
                'identity' => $p['identity'],
                'external_id' => $p['external_id'],
                'store' => $p['store'],
                'sku' => $p['sku'],
                'stage1_status' => $p['stage1_status'],
                'stage1_eligible' => $g0,
                'gates' => ['G0' => $g0, 'G1' => $g1, 'G2' => $g2],
                'indexes' => $indexes,
                'O' => $indexes['O'],
                'C' => $indexes['C'],
                'R' => $indexes['R'],
                'index_reasons' => $indexReasons,
                'components' => $componentsOut,
                'status_detail' => [
                    'primary_class' => $primaryClass,
                    'missing_components' => $missingComponents,
                    'non_informative_components' => $nonInformative,
                ],
                'raw' => [
                    'title' => $p['title'],
                    'display_price' => $p['display_price'],
                    'suggested_price' => $p['suggested_price'],
                    'display_stock' => $p['display_stock'],
                    'categories' => $p['categories'],
                    'category_stratum' => $p['stratum'],
                    'stratum' => $p['stratum'],
                    'warehouse' => $p['warehouse'],
                    'observed_ts' => $p['observed_ts'],
                    'age_days' => $p['age_days'],
                ],
            ];
        }

        $includedComponents = [
            'O' => array_values(array_filter(self::O_COMPONENTS, static fn(string $c): bool => $included[$c])),
            'C' => array_values(array_filter(self::C_COMPONENTS, static fn(string $c): bool => $included[$c])),
            'R' => array_values(array_filter(self::R_COMPONENTS, static fn(string $c): bool => $included[$c])),
        ];

        return [
            'as_of' => $asOf,
            'population' => $population,
            'manifest' => [
                'version' => self::VERSION,
                'as_of' => $asOf,
                'population' => $population,
                'basis_n' => $basisN,
                'non_informative' => $nonInformative,
                'included_components' => $includedComponents,
                'weighting' => 'equal_among_included',
                'gates_configured' => ['G1' => $floorC !== null, 'G2' => $ceilingR !== null],
                'gate_config' => [
                    'confidence_floor' => $floorC === null ? null : (float) $floorC,
                    'risk_ceiling' => $ceilingR === null ? null : (float) $ceilingR,
                ],
            ],
            'rows' => $rowsOut,
        ];
    }

    // --- Pareto ------------------------------------------------------------------

    public static function paretoLayers(array $rows): array
    {
        $entriesInternal = [];
        $index = 0;
        foreach ($rows as $row) {
            $p = self::parseRow(is_array($row) ? $row : [], null);
            $stockKnown = $p['display_stock'] !== null && $p['display_stock'] >= 0;
            $track = $stockKnown ? 'stock_known' : 'stock_unknown';

            $reason = null;
            if ($p['stratum'] === '') {
                $reason = 'category_missing';
            } elseif ($p['suggested_price'] === null) {
                $reason = 'suggested_price_missing';
            } elseif ($p['suggested_price'] <= 0) {
                $reason = 'suggested_not_positive';
            } elseif ($p['display_price'] === null || $p['display_price'] < 0) {
                $reason = 'display_price_missing_or_invalid';
            }

            $amount = null;
            $ratio = null;
            if ($reason === null) {
                $amount = $p['suggested_price'] - $p['display_price'];
                $ratio = (float) $amount / (float) $p['suggested_price'];
            }

            $entriesInternal[] = [
                'identity' => $p['identity'],
                'external_id' => $p['external_id'],
                'sku' => $p['sku'],
                'store' => $p['store'],
                'stratum' => $p['stratum'],
                'track' => $track,
                'layer' => null,
                'reason' => $reason,
                'amount' => $amount,
                'ratio' => $ratio,
                'stock' => $stockKnown ? $p['display_stock'] : null,
                '_index' => $index,
            ];
            ++$index;
        }

        // Group rankable rows by stratum/track; single-pass layering in
        // desc-lexicographic objective order (see class docblock).
        $groups = [];
        foreach ($entriesInternal as $i => $entry) {
            if ($entry['reason'] === null) {
                $groups[$entry['stratum'] . "\x00" . $entry['track']][] = $i;
            }
        }
        foreach ($groups as $memberIndexes) {
            usort($memberIndexes, static function (int $a, int $b) use ($entriesInternal): int {
                $ea = $entriesInternal[$a];
                $eb = $entriesInternal[$b];
                $cmp = $eb['amount'] <=> $ea['amount'];
                if ($cmp !== 0) {
                    return $cmp;
                }
                $cmp = $eb['ratio'] <=> $ea['ratio'];
                if ($cmp !== 0) {
                    return $cmp;
                }
                $cmp = ($eb['stock'] ?? 0) <=> ($ea['stock'] ?? 0);
                if ($cmp !== 0) {
                    return $cmp;
                }
                $cmp = strcmp((string) ($ea['sku'] ?? ''), (string) ($eb['sku'] ?? ''));
                if ($cmp !== 0) {
                    return $cmp;
                }
                $cmp = strcmp($ea['external_id'], $eb['external_id']);
                if ($cmp !== 0) {
                    return $cmp;
                }
                $cmp = strcmp($ea['identity'], $eb['identity']);
                if ($cmp !== 0) {
                    return $cmp;
                }
                return $ea['_index'] <=> $eb['_index'];
            });

            $processed = [];
            foreach ($memberIndexes as $i) {
                $entry = $entriesInternal[$i];
                $layer = 1;
                foreach ($processed as $cand) {
                    if (self::dominates($cand, $entry)) {
                        $layer = max($layer, $cand['layer'] + 1);
                    }
                }
                $entriesInternal[$i]['layer'] = $layer;
                $processed[] = [
                    'amount' => $entry['amount'],
                    'ratio' => $entry['ratio'],
                    'stock' => $entry['stock'],
                    'layer' => $layer,
                ];
            }
        }

        $entries = [];
        foreach ($entriesInternal as $entry) {
            $entries[] = [
                'identity' => $entry['identity'],
                'external_id' => $entry['external_id'],
                'sku' => $entry['sku'],
                'store' => $entry['store'],
                'stratum' => $entry['stratum'],
                'track' => $entry['track'],
                'layer' => $entry['layer'],
                'dominated' => $entry['layer'] !== null && $entry['layer'] > 1,
                'reason' => $entry['reason'],
                'objectives' => [
                    'amount' => $entry['amount'],
                    'ratio' => $entry['ratio'] === null ? null : self::roundHalfUp($entry['ratio'], 6),
                    'stock' => $entry['stock'],
                ],
                '_index' => $entry['_index'],
            ];
        }
        usort($entries, static function (array $a, array $b): int {
            $cmp = strcmp($a['stratum'], $b['stratum']);
            if ($cmp !== 0) {
                return $cmp;
            }
            $cmp = strcmp($a['track'], $b['track']);
            if ($cmp !== 0) {
                return $cmp;
            }
            $cmp = strcmp((string) ($a['sku'] ?? ''), (string) ($b['sku'] ?? ''));
            if ($cmp !== 0) {
                return $cmp;
            }
            $cmp = strcmp($a['external_id'], $b['external_id']);
            if ($cmp !== 0) {
                return $cmp;
            }
            $cmp = strcmp($a['identity'], $b['identity']);
            if ($cmp !== 0) {
                return $cmp;
            }
            return $a['_index'] <=> $b['_index'];
        });

        $strata = [];
        foreach ($entries as $entry) {
            $stratum = $entry['stratum'];
            $track = $entry['track'];
            if (!isset($strata[$stratum][$track])) {
                $strata[$stratum][$track] = [
                    'rankable' => 0,
                    'unrankable' => 0,
                    'layers' => [],
                    'frontier_size' => 0,
                ];
            }
            if ($entry['layer'] === null) {
                ++$strata[$stratum][$track]['unrankable'];
            } else {
                ++$strata[$stratum][$track]['rankable'];
                $layer = $entry['layer'];
                $strata[$stratum][$track]['layers'][$layer] = ($strata[$stratum][$track]['layers'][$layer] ?? 0) + 1;
                if ($layer === 1) {
                    ++$strata[$stratum][$track]['frontier_size'];
                }
            }
        }
        ksort($strata, SORT_STRING);
        foreach ($entries as &$entry) {
            unset($entry['_index']);
        }
        unset($entry);
        $rankable = 0;
        foreach ($strata as &$tracks) {
            foreach ($tracks as &$stats) {
                ksort($stats['layers'], SORT_NUMERIC);
                $rankable += $stats['rankable'];
            }
            unset($stats);
        }
        unset($tracks);
        // by_identity without the internal index key.
        $byIdentityClean = [];
        foreach ($entries as $entry) {
            $byIdentityClean[$entry['identity']] = $entry;
        }

        return [
            'layers' => $entries,
            'by_identity' => $byIdentityClean,
            'manifest' => [
                'total' => count($entries),
                'rankable' => $rankable,
                'unrankable' => count($entries) - $rankable,
                'strata' => $strata,
            ],
        ];
    }

    // --- queue / merge / summarize ----------------------------------------------

    public static function queueOrder(array $scoredRows): array
    {
        $rows = [];
        foreach ($scoredRows as $row) {
            if (is_array($row)) {
                $rows[] = $row;
            }
        }
        usort($rows, static function (array $a, array $b): int {
            $cmp = self::cmpNullsLast(self::layerOf($a), self::layerOf($b), true);
            if ($cmp !== 0) {
                return $cmp;
            }
            $cmp = self::cmpNullsLast(self::indexOf($a, 'O'), self::indexOf($b, 'O'), false);
            if ($cmp !== 0) {
                return $cmp;
            }
            $cmp = self::cmpNullsLast(self::indexOf($a, 'C'), self::indexOf($b, 'C'), false);
            if ($cmp !== 0) {
                return $cmp;
            }
            $cmp = self::cmpNullsLast(self::indexOf($a, 'R'), self::indexOf($b, 'R'), true);
            if ($cmp !== 0) {
                return $cmp;
            }
            $cmp = strcmp(self::stringOf($a, ['store']), self::stringOf($b, ['store']));
            if ($cmp !== 0) {
                return $cmp;
            }
            $cmp = strcmp(self::stringOf($a, ['external_id']), self::stringOf($b, ['external_id']));
            if ($cmp !== 0) {
                return $cmp;
            }
            return strcmp(self::stringOf($a, ['identity']), self::stringOf($b, ['identity']));
        });

        $identities = [];
        foreach ($rows as $row) {
            $identities[] = self::stringOf($row, ['identity']);
        }
        return [
            'ordered_identities' => $identities,
            'rows' => $rows,
        ];
    }

    public static function withParetoLayers(array $scoredRows, mixed $paretoResult): array
    {
        $byIdentity = [];
        if (is_array($paretoResult)) {
            if (isset($paretoResult['by_identity']) && is_array($paretoResult['by_identity'])) {
                $byIdentity = $paretoResult['by_identity'];
            } elseif (isset($paretoResult['layers']) && is_array($paretoResult['layers'])) {
                foreach ($paretoResult['layers'] as $entry) {
                    if (is_array($entry) && isset($entry['identity'])) {
                        $byIdentity[(string) $entry['identity']] = $entry;
                    }
                }
            } elseif (array_is_list($paretoResult)) {
                foreach ($paretoResult as $entry) {
                    if (is_array($entry) && isset($entry['identity'])) {
                        $byIdentity[(string) $entry['identity']] = $entry;
                    }
                }
            }
        }

        $out = [];
        foreach ($scoredRows as $row) {
            if (!is_array($row)) {
                continue;
            }
            $identity = self::stringOf($row, ['identity']);
            $entry = $byIdentity[$identity] ?? null;
            $row['pareto'] = $entry;
            $row['pareto_layer'] = $entry['layer'] ?? null;
            $row['pareto_stratum'] = $entry['stratum'] ?? null;
            $row['pareto_track'] = $entry['track'] ?? null;
            $row['pareto_dominated'] = ($entry['layer'] ?? null) !== null && ($entry['layer'] ?? 0) > 1;
            $row['layer'] = $entry['layer'] ?? null;
            $row['stratum'] = $entry['stratum'] ?? ($row['stratum'] ?? self::stratumOf($row));
            $out[] = $row;
        }
        return $out;
    }

    public static function summarize(array $records): array
    {
        $total = 0;
        $g1Fail = 0;
        $g2Fail = 0;
        $availability = ['O' => 0, 'C' => 0, 'R' => 0];
        $layers = [];
        foreach ($records as $record) {
            if (!is_array($record)) {
                continue;
            }
            ++$total;
            $gates = $record['gates'] ?? null;
            $g1 = is_array($gates) ? ($gates['G1'] ?? null) : ($record['G1'] ?? null);
            $g2 = is_array($gates) ? ($gates['G2'] ?? null) : ($record['G2'] ?? null);
            if ($g1 === 'fail') {
                ++$g1Fail;
            }
            if ($g2 === 'fail') {
                ++$g2Fail;
            }
            foreach (['O', 'C', 'R'] as $index) {
                if (self::indexOf($record, $index) !== null) {
                    ++$availability[$index];
                }
            }
            $layer = self::layerOf($record);
            if ($layer !== null && $layer >= 1) {
                $stratum = self::stratumOf($record);
                $layers[$stratum][$layer] = ($layers[$stratum][$layer] ?? 0) + 1;
            }
        }
        ksort($layers, SORT_STRING);
        foreach ($layers as &$counts) {
            ksort($counts, SORT_NUMERIC);
        }
        unset($counts);

        return [
            'total' => $total,
            'gates' => ['G1_fail' => $g1Fail, 'G2_fail' => $g2Fail],
            'layers' => $layers,
            'index_availability' => $availability,
        ];
    }

    // --- row parsing ---------------------------------------------------------

    private static function parseRow(array $row, ?int $asOf): array
    {
        $pick = static function (array $keys) use ($row): mixed {
            foreach ($keys as $key) {
                if (array_key_exists($key, $row)) {
                    return $row[$key];
                }
            }
            $payload = $row['payload'] ?? null;
            if (is_array($payload)) {
                foreach ($keys as $key) {
                    if (array_key_exists($key, $payload)) {
                        return $payload[$key];
                    }
                }
            }
            return null;
        };

        $categories = [];
        foreach (['categories', 'category'] as $key) {
            $source = null;
            $found = false;
            foreach ([$row, is_array($row['payload'] ?? null) ? $row['payload'] : []] as $candidate) {
                if (is_array($candidate) && array_key_exists($key, $candidate)) {
                    $source = $candidate[$key];
                    $found = true;
                    break;
                }
            }
            if ($found) {
                $categories = self::categoriesFrom($source);
                break;
            }
        }
        $stratumParts = [];
        foreach ($categories as $label) {
            $normalized = self::normalizeCategoryString($label);
            if ($normalized !== '' && !in_array($normalized, $stratumParts, true)) {
                $stratumParts[] = $normalized;
            }
        }
        $stratum = implode(',', $stratumParts);

        $observedTs = null;
        if (isset($row['observed_ts']) && is_int($row['observed_ts'])) {
            $observedTs = $row['observed_ts'];
        } else {
            $observedAt = $pick(['observed_at']);
            if (is_string($observedAt) && $observedAt !== '') {
                $observedTs = self::parseObservedAt($observedAt);
            }
        }

        $ageDays = null;
        if (isset($row['age_days']) && is_int($row['age_days'])) {
            $ageDays = $row['age_days'];
        } elseif ($observedTs !== null && $asOf !== null) {
            $ageDays = self::floorDiv($asOf - $observedTs, 86400);
        }
        // $asOf === null (paretoLayers): age is not computable there and
        // Pareto never uses it; it stays null rather than being invented.

        $stage1Status = $row['stage1_status'] ?? null;
        $stage1Eligible = null;
        if (isset($row['stage1_eligible']) && is_bool($row['stage1_eligible'])) {
            $stage1Eligible = $row['stage1_eligible'];
        }

        return [
            'identity' => self::strOrEmpty($pick(['identity'])),
            'external_id' => self::strOrEmpty($pick(['external_id'])),
            'store' => self::strOrEmpty($pick(['store'])),
            'sku' => self::strOrNull($pick(['sku'])),
            'title' => self::strOrEmpty($pick(['title'])),
            'display_price' => self::intOrNull($pick(['display_price', 'display_price_cop', 'price_cop', 'price'])),
            'suggested_price' => self::intOrNull($pick(['suggested_price', 'suggested_price_cop', 'suggested_cop', 'suggested'])),
            'display_stock' => self::intOrNull($pick(['display_stock', 'stock_reported', 'stock'])),
            'categories' => $categories,
            'stratum' => $stratum,
            'warehouse' => self::strOrNull($pick(['warehouse'])),
            'observed_ts' => $observedTs,
            'age_days' => $ageDays,
            'stage1_status' => is_string($stage1Status) ? $stage1Status : null,
            'stage1_eligible' => $stage1Eligible,
            'tokens' => [],
        ];
    }

    private static function g0Eligible(array $parsed): bool
    {
        if ($parsed['stage1_status'] !== null) {
            return $parsed['stage1_status'] === 'apto';
        }
        if ($parsed['stage1_eligible'] !== null) {
            return $parsed['stage1_eligible'];
        }
        return false;
    }

    /** @return array{0:?float,1:?float} [confidence_floor, risk_ceiling] */
    private static function gateConfig(array $config): array
    {
        $floor = $config['confidence_floor'] ?? $config['F_C'] ?? null;
        $ceiling = $config['risk_ceiling'] ?? $config['F_R'] ?? null;
        $valid = static function (mixed $value): ?float {
            if (!is_int($value) && !is_float($value)) {
                return null;
            }
            $f = (float) $value;
            if (!is_finite($f) || $f < 0.0 || $f > 100.0) {
                return null;
            }
            return $f;
        };
        return [$valid($floor), $valid($ceiling)];
    }

    private static function dominates(array $a, array $b): bool
    {
        if ($a['amount'] < $b['amount'] || $a['ratio'] < $b['ratio']) {
            return false;
        }
        if ($a['stock'] !== null && $b['stock'] !== null && $a['stock'] < $b['stock']) {
            return false;
        }
        return $a['amount'] > $b['amount']
            || $a['ratio'] > $b['ratio']
            || ($a['stock'] !== null && $b['stock'] !== null && $a['stock'] > $b['stock']);
    }

    // --- percentile internals ---------------------------------------------------

    /** @return list<int|float|null> */
    private static function numericValues(array $values): array
    {
        $out = [];
        foreach ($values as $value) {
            if (is_int($value)) {
                $out[] = $value;
            } elseif (is_float($value) && is_finite($value)) {
                $out[] = $value;
            } else {
                $out[] = null;
            }
        }
        return array_values($out);
    }

    /**
     * Exact midrank scores aligned to input order.
     * @param array<int,int|float|null> $values
     * @return array{scores: array<int,float|null>, basis: int, zero_variance: bool}
     */
    private static function percentileExactAligned(array $values): array
    {
        $scores = array_fill(0, count($values), null);
        $valid = [];
        foreach ($values as $i => $value) {
            if ($value !== null) {
                $valid[] = [$i, $value];
            }
        }
        $basis = count($valid);
        if ($basis === 0) {
            return ['scores' => $scores, 'basis' => 0, 'zero_variance' => false];
        }
        usort($valid, static fn(array $a, array $b): int => $a[1] <=> $b[1]);

        $zeroVariance = true;
        $first = $valid[0][1];
        foreach ($valid as $entry) {
            if ($entry[1] != $first) {
                $zeroVariance = false;
                break;
            }
        }

        $pos = 0;
        while ($pos < $basis) {
            $end = $pos + 1;
            while ($end < $basis && $valid[$end][1] == $valid[$pos][1]) {
                ++$end;
            }
            $eq = $end - $pos;
            $pr = 100.0 * ((float) $pos + 0.5 * (float) $eq) / (float) $basis;
            for ($k = $pos; $k < $end; ++$k) {
                $scores[$valid[$k][0]] = $pr;
            }
            $pos = $end;
        }
        return ['scores' => $scores, 'basis' => $basis, 'zero_variance' => $zeroVariance];
    }

    // --- small helpers ---------------------------------------------------------

    private static function roundHalfUp(float $value, int $decimals): float
    {
        $rounded = round($value, $decimals, PHP_ROUND_HALF_UP);
        // Normalize -0.0 to 0.0 for stable presentation/equality.
        return $rounded === 0.0 ? 0.0 : $rounded;
    }

    private static function floorDiv(int $a, int $b): int
    {
        $q = intdiv($a, $b);
        if (($a % $b !== 0) && (($a < 0) !== ($b < 0))) {
            --$q;
        }
        return $q;
    }

    private static function layerOf(array $row): ?int
    {
        $candidates = [
            $row['pareto_layer'] ?? null,
            $row['layer'] ?? null,
            is_array($row['pareto'] ?? null) ? ($row['pareto']['layer'] ?? null) : null,
        ];
        foreach ($candidates as $candidate) {
            if (is_int($candidate)) {
                return $candidate;
            }
        }
        return null;
    }

    private static function indexOf(array $row, string $index): int|float|null
    {
        $indexes = $row['indexes'] ?? null;
        $value = null;
        if (is_array($indexes) && array_key_exists($index, $indexes)) {
            $value = $indexes[$index];
        } elseif (array_key_exists($index, $row)) {
            $value = $row[$index];
        }
        return (is_int($value) || is_float($value)) && !(is_float($value) && !is_finite($value))
            ? $value : null;
    }

    private static function stratumOf(array $row): string
    {
        foreach (['stratum', 'pareto_stratum'] as $key) {
            if (isset($row[$key]) && is_string($row[$key])) {
                return $row[$key];
            }
        }
        if (is_array($row['pareto'] ?? null) && isset($row['pareto']['stratum']) && is_string($row['pareto']['stratum'])) {
            return $row['pareto']['stratum'];
        }
        $raw = is_array($row['raw'] ?? null) ? $row['raw'] : [];
        foreach (['category_stratum', 'stratum'] as $key) {
            if (isset($raw[$key]) && is_string($raw[$key])) {
                return $raw[$key];
            }
        }
        // Derive from categories/category when present.
        $categories = self::categoriesFrom($row['categories'] ?? $row['category'] ?? $raw['categories'] ?? $raw['category'] ?? null);
        $parts = [];
        foreach ($categories as $label) {
            $normalized = self::normalizeCategoryString($label);
            if ($normalized !== '' && !in_array($normalized, $parts, true)) {
                $parts[] = $normalized;
            }
        }
        return implode(',', $parts);
    }

    private static function stringOf(array $row, array $keys): string
    {
        foreach ($keys as $key) {
            $value = $row[$key] ?? null;
            if (is_string($value)) {
                return $value;
            }
            if (is_int($value)) {
                return (string) $value;
            }
        }
        $raw = is_array($row['raw'] ?? null) ? $row['raw'] : [];
        foreach ($keys as $key) {
            $value = $raw[$key] ?? null;
            if (is_string($value)) {
                return $value;
            }
            if (is_int($value)) {
                return (string) $value;
            }
        }
        return '';
    }

    private static function cmpNullsLast(int|float|null $a, int|float|null $b, bool $ascending): int
    {
        if ($a === null && $b === null) {
            return 0;
        }
        if ($a === null) {
            return 1;
        }
        if ($b === null) {
            return -1;
        }
        return $ascending ? ($a <=> $b) : ($b <=> $a);
    }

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
            '!Y-m-d\TH:i:s.u\Z', '!Y-m-d\TH:i:s.v\Z', '!Y-m-d\TH:i:s.uP',
            '!Y-m-d\TH:i:s.vP', '!Y-m-d\TH:i:s.u', '!Y-m-d\TH:i:s.v',
            '!Y-m-d\TH:i:s\Z', '!Y-m-d\TH:i:sP', '!Y-m-d\TH:i:s',
        ];
        $utc = new \DateTimeZone('UTC');
        foreach ($formats as $format) {
            $dt = \DateTimeImmutable::createFromFormat($format, $value, $utc);
            if ($dt !== false && $dt->format(substr($format, 1)) === $value) {
                return $dt->getTimestamp();
            }
        }
        return null;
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

    private static function mbLower(string $value): string
    {
        return function_exists('mb_strtolower') ? mb_strtolower($value, 'UTF-8') : strtolower($value);
    }

    private static function mbLen(string $value): int
    {
        return function_exists('mb_strlen') ? mb_strlen($value, 'UTF-8') : strlen($value);
    }
}

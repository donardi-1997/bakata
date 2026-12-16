<?php
declare(strict_types=1);

require __DIR__ . '/../wp-content/plugins/bakata-core/src/Intelligence/OpportunityScore.php';

use Bakata\Core\Intelligence\OpportunityScore as Bos;

$GLOBALS['ck_count'] = 0;
function ck(bool $ok): void
{
    ++$GLOBALS['ck_count'];
    if (!$ok) {
        throw new RuntimeException('Assertion failed');
    }
}
function ckFloat(float $actual, float $expected): void
{
    ck(abs($actual - $expected) < 1e-9);
}

const ASOF = 1796830000;

/*
 * Toy universe reproducing methodology §7.5 (synthetic rows A-E, one store).
 * Hand-derived raw fields giving the documented component table:
 *   stock:      D=0,B=20,E=30,A=40,C=50        -> O1 PR 70/30/90/10/50 (A..E)
 *   ratio:      E=0,B=D=0.2,A=0.5,C=0.75        -> O2 PR 70/40/90/40/10
 *     via display/suggested: A 20000/40000, B 20000/25000, C 30000/120000,
 *     D 10000/12500, E 40000/40000 (also gives R3 PR 40/40/70/10/90).
 *   category:   Hogar x3 (A,B,E), Jardin x2 (C,D) -> O3 PRinv 30/30/80/80/30.
 *   titles:     A=B "comun parejauno" (df 4 + df 2, identical => title dup),
 *               C/D "comun parejados unicoX" (df 4 + df 2 + df 1),
 *               E two df-1 tokens only -> O4 PR 20/20/60/60/90.
 *   ages (d):   A=B=E=1, C=D=10                 -> C1 PRinv 70/70/20/20/70.
 *   warehouse:  Central x2 (A,B), Norte x2 (C,D), Sur x1 (E)
 *               -> C3 checks (a pass all, b: E fails, c pass all) and
 *                  R2 PRinv 40/40/40/40/90.
 *   sku:        distinct A-D, E missing -> C2 E=6/7; C4: A,B dup=1 (title
 *               twin) => 50, others 100.
 * Expected indexes (exact component means): A(47.5,80,40) B(30,80,40)
 * C(80,80,55) D(47.5,80,25) E(45,80.6,90) — §7.5 table, 2dp.
 */
function toyRows(): array
{
    $mk = static function (string $id, array $over): array {
        return array_merge([
            'identity' => $id,
            'external_id' => 'ext-' . $id,
            'store' => 'Tienda uno',
            'sku' => 'SKU-' . $id,
            'title' => 'titulo ' . $id . 'test',
            'display_price' => 10000,
            'suggested_price' => 20000,
            'display_stock' => 10,
            'categories' => ['Hogar'],
            'warehouse' => 'Central',
            'observed_ts' => ASOF - 86400,
            'stage1_status' => 'apto',
        ], $over);
    };
    return [
        $mk('A', [
            'title' => 'comun parejauno', 'display_stock' => 40,
            'display_price' => 20000, 'suggested_price' => 40000,
            'categories' => ['Hogar'], 'warehouse' => 'Central',
            'observed_ts' => ASOF - 86400,
        ]),
        $mk('B', [
            'title' => 'comun parejauno', 'display_stock' => 20,
            'display_price' => 20000, 'suggested_price' => 25000,
            'categories' => ['Hogar'], 'warehouse' => 'Central',
            'observed_ts' => ASOF - 86400,
        ]),
        $mk('C', [
            'title' => 'comun parejados unicoc', 'display_stock' => 50,
            'display_price' => 30000, 'suggested_price' => 120000,
            'categories' => ['Jardin'], 'warehouse' => 'Norte',
            'observed_ts' => ASOF - 10 * 86400,
        ]),
        $mk('D', [
            'title' => 'comun parejados unicod', 'display_stock' => 0,
            'display_price' => 10000, 'suggested_price' => 12500,
            'categories' => ['Jardin'], 'warehouse' => 'Norte',
            'observed_ts' => ASOF - 10 * 86400,
            'stage1_status' => 'descartado_temporal',
        ]),
        $mk('E', [
            'title' => 'unoexclusivo dosexclusivo', 'display_stock' => 30,
            'display_price' => 40000, 'suggested_price' => 40000,
            'categories' => ['Hogar'], 'warehouse' => 'Sur',
            'observed_ts' => ASOF - 86400,
            'sku' => null,
        ]),
    ];
}

function byId(array $rows): array
{
    $out = [];
    foreach ($rows as $row) {
        $out[$row['identity']] = $row;
    }
    return $out;
}

// --- percentileRank: midrank, ties, inversion, nulls ------------------------------
ck(Bos::percentileRank([10, 20, 20, 30, 40]) === [10.0, 40.0, 40.0, 70.0, 90.0]);
ck(Bos::percentileRankInverted([10, 20, 20, 30, 40]) === [90.0, 60.0, 60.0, 30.0, 10.0]);
ck(Bos::percentileRankInv([10, 20, 20, 30, 40]) === [90.0, 60.0, 60.0, 30.0, 10.0]);
ck(Bos::percentileRank([]) === []);
ck(Bos::percentileRank([42]) === [50.0]);
ck(Bos::percentileRank([10, null, 30]) === [25.0, null, 75.0]);
ck(Bos::percentileRank([30, 10, 20]) === [83.33, 16.67, 50.0]);
ck(Bos::percentileRank(['x', true, 10]) === [null, null, 50.0]);
ck(Bos::percentileRank([0.5, 0.25]) === [75.0, 25.0]);
echo "percentile midrank PASS\n";

// --- tokenizer + category normalization ----------------------------------------------
ck(Bos::tokenizeTitle('  Hogar-Cocina_Parrilla 22 ABC ab luz ') === ['hogar', 'cocina', 'parrilla', 'abc', 'luz']);
ck(Bos::tokenizeTitle('Niño CAFÉ térmo niño') === ['niño', 'café', 'térmo']);
ck(Bos::tokenizeTitle('') === [] && Bos::tokenizeTitle('  a b 12 ') === []);
ck(Bos::normalizeCategoryString("  HoGar\t  DEL   Sur ") === 'hogar del sur');
echo "tokenizer/normalization PASS\n";

// --- toy BOS §7.5 -----------------------------------------------------------------------
$computed = Bos::compute(toyRows(), ASOF);
ck(array_keys($computed) === ['as_of', 'population', 'manifest', 'rows']);
ck($computed['as_of'] === ASOF && $computed['population'] === 5);
ck($computed['manifest']['version'] === 'bos-1.0.0');
ck($computed['manifest']['non_informative'] === []);
ck($computed['manifest']['basis_n'] === [
    'O1' => 5, 'O2' => 5, 'O3' => 5, 'O4' => 5, 'C1' => 5,
    'C2' => 5, 'C3' => 5, 'C4' => 5, 'R2' => 5, 'R3' => 5,
]);
ck($computed['manifest']['included_components'] === [
    'O' => ['O1', 'O2', 'O3', 'O4'],
    'C' => ['C1', 'C2', 'C3', 'C4'],
    'R' => ['R2', 'R3'],
]);
ck($computed['manifest']['gates_configured'] === ['G1' => false, 'G2' => false]);

$expected = [
    'A' => ['O' => 47.5, 'C' => 80.0, 'R' => 40.0],
    'B' => ['O' => 30.0, 'C' => 80.0, 'R' => 40.0],
    'C' => ['O' => 80.0, 'C' => 80.0, 'R' => 55.0],
    'D' => ['O' => 47.5, 'C' => 80.0, 'R' => 25.0],
    'E' => ['O' => 45.0, 'C' => 80.6, 'R' => 90.0],
];
$expectedComponents = [
    'A' => ['O1' => 70.0, 'O2' => 70.0, 'O3' => 30.0, 'O4' => 20.0, 'C1' => 70.0, 'C2' => 100.0, 'C3' => 100.0, 'C4' => 50.0, 'R2' => 40.0, 'R3' => 40.0],
    'B' => ['O1' => 30.0, 'O2' => 40.0, 'O3' => 30.0, 'O4' => 20.0, 'C1' => 70.0, 'C2' => 100.0, 'C3' => 100.0, 'C4' => 50.0, 'R2' => 40.0, 'R3' => 40.0],
    'C' => ['O1' => 90.0, 'O2' => 90.0, 'O3' => 80.0, 'O4' => 60.0, 'C1' => 20.0, 'C2' => 100.0, 'C3' => 100.0, 'C4' => 100.0, 'R2' => 40.0, 'R3' => 70.0],
    'D' => ['O1' => 10.0, 'O2' => 40.0, 'O3' => 80.0, 'O4' => 60.0, 'C1' => 20.0, 'C2' => 100.0, 'C3' => 100.0, 'C4' => 100.0, 'R2' => 40.0, 'R3' => 10.0],
    'E' => ['O1' => 50.0, 'O2' => 10.0, 'O3' => 30.0, 'O4' => 90.0, 'C1' => 70.0, 'C2' => 85.71, 'C3' => 66.67, 'C4' => 100.0, 'R2' => 90.0, 'R3' => 90.0],
];
$rowsById = byId($computed['rows']);
foreach ($expected as $id => $triple) {
    $row = $rowsById[$id];
    ck($row['indexes'] === $triple);
    ck($row['O'] === $triple['O'] && $row['C'] === $triple['C'] && $row['R'] === $triple['R']);
    ck($row['index_reasons'] === ['O' => null, 'C' => null, 'R' => null]);
    foreach ($expectedComponents[$id] as $code => $score) {
        ck($row['components'][$code]['score'] === $score);
        ck($row['components'][$code]['included'] === true && $row['components'][$code]['reason'] === null);
        ck($row['components'][$code]['basis_n'] === 5);
    }
    ck($row['status_detail']['primary_class'] === null || $id === 'D');
}
// D is G0-ineligible by caller passthrough only (stock=0 is Stage-1's call).
ck($rowsById['D']['gates'] === ['G0' => false, 'G1' => 'not_configured', 'G2' => 'not_configured']);
ck($rowsById['D']['status_detail']['primary_class'] === 'stage1_ineligible');
ck($rowsById['A']['gates']['G0'] === true && $rowsById['A']['status_detail']['primary_class'] === null);

// Spot-check raws/details against hand values.
$a = $rowsById['A'];
ck($a['components']['O1']['raw'] === 40 && $a['components']['O1']['percentile'] === 70.0);
ckFloat($a['components']['O2']['raw'], 0.5);
ck($a['components']['O3']['raw'] === 3);
ckFloat($a['components']['O4']['raw'], 1.437734); // (ln(6/5)+1 + ln(6/3)+1)/2
ck($a['components']['O4']['detail']['tokens'] === ['comun', 'parejauno']);
ck($a['components']['C1']['raw'] === 1);
ck($a['components']['C2']['raw'] === 7 && $a['components']['C2']['percentile'] === null);
ck($a['components']['C4']['raw'] === 1 && $a['components']['C4']['detail'] === ['dup' => 1, 'sku_group' => 1, 'title_group' => 2]);
$e = $rowsById['E'];
ckFloat($e['components']['O4']['raw'], 2.098612);
ck($e['components']['C2']['raw'] === 6 && $e['components']['C2']['detail']['missing_fields'] === ['sku']);
ck($e['components']['C3']['detail']['checks'] === ['suggested_ge_display' => true, 'warehouse_seen_twice' => false, 'category_seen_twice' => true]);
ckFloat($e['components']['C3']['raw'], 0.666667);
ck($e['components']['R2']['raw'] === 1);
ck($e['raw']['category_stratum'] === 'hogar' && $rowsById['C']['raw']['stratum'] === 'jardin');
echo "toy BOS section 7.5 PASS\n";

// Population-order independence: reversed input, same per-identity indexes.
$reversed = Bos::compute(array_reverse(toyRows()), ASOF);
$revById = byId($reversed['rows']);
foreach ($expected as $id => $triple) {
    ck($revById[$id]['indexes'] === $triple);
}
// Determinism: identical call -> identical output.
ck(Bos::compute(toyRows(), ASOF) === $computed);
echo "determinism PASS\n";

// --- null propagation (all-components-or-null per index) ----------------------------------
$rows = toyRows();
$rows[0]['display_stock'] = null;
$out = byId(Bos::compute($rows, ASOF)['rows']);
ck($out['A']['indexes']['O'] === null);
ck($out['A']['index_reasons']['O'] === 'missing_component:O1');
ck($out['A']['components']['O1']['raw'] === null && $out['A']['components']['O1']['score'] === null);
ck($out['A']['components']['O1']['reason'] === 'missing');
ck($out['A']['indexes']['C'] === 76.43 && $out['A']['indexes']['R'] === 40.0);
ck($out['A']['status_detail']['missing_components'] === ['O1']);

$rows = toyRows();
$rows[1]['title'] = '';
$out = byId(Bos::compute($rows, ASOF)['rows']);
ck($out['B']['indexes']['O'] === null && $out['B']['index_reasons']['O'] === 'missing_component:O4');
ck($out['B']['components']['O4']['raw'] === null);

$rows = toyRows();
$rows[2]['categories'] = [];
$out = byId(Bos::compute($rows, ASOF)['rows']);
ck($out['C']['indexes']['O'] === null && $out['C']['index_reasons']['O'] === 'missing_component:O3');
ck($out['C']['components']['O3']['raw'] === null);
ck($out['C']['components']['C3']['score'] === 100.0); // category check not applicable

$rows = toyRows();
$rows[3]['suggested_price'] = null;
$out = byId(Bos::compute($rows, ASOF)['rows']);
ck($out['D']['indexes']['O'] === null && $out['D']['index_reasons']['O'] === 'missing_component:O2');
ck($out['D']['components']['O2']['raw'] === null);

// Missing observation -> C1 missing -> C null, others unaffected.
$rows = toyRows();
unset($rows[0]['observed_ts']);
$out = byId(Bos::compute($rows, ASOF)['rows']);
ck($out['A']['indexes']['C'] === null && $out['A']['index_reasons']['C'] === 'missing_component:C1');
ck($out['A']['components']['C1']['raw'] === null);
ck($out['A']['indexes']['R'] === 40.0);
echo "null propagation PASS\n";

// --- NON_INFORMATIVE zero-variance handling --------------------------------------------------
$rows = toyRows();
foreach ($rows as &$row) {
    $row['display_stock'] = 42;
}
unset($row);
$result = Bos::compute($rows, ASOF);
ck($result['manifest']['non_informative'] === ['O1']);
ck($result['manifest']['included_components']['O'] === ['O2', 'O3', 'O4']);
$out = byId($result['rows']);
ck($out['A']['components']['O1']['score'] === 50.0);
ck($out['A']['components']['O1']['included'] === false && $out['A']['components']['O1']['reason'] === 'non_informative');
// A: (70 + 30 + 20) / 3 = 40 over the renormalised remainder.
ck($out['A']['indexes']['O'] === 40.0);

// A row missing the excluded component still computes O from the remainder.
$rows[0]['display_stock'] = null;
$result = Bos::compute($rows, ASOF);
ck($result['manifest']['non_informative'] === ['O1']);
$out = byId($result['rows']);
ck($out['A']['components']['O1']['raw'] === null && $out['A']['components']['O1']['reason'] === 'non_informative');
ck($out['A']['indexes']['O'] === 40.0);

// All percentile components constant -> O and R null, C from absolutes.
// C = (100 + 100 + 100/3) / 3 = 77.78 (C1 excluded; C4 dup=2 from title group 3).
$sameRows = [];
for ($i = 1; $i <= 3; ++$i) {
    $sameRows[] = [
        'identity' => 'same-' . $i,
        'external_id' => 's' . $i,
        'store' => 'Tienda uno',
        'sku' => 'SKU-S' . $i,
        'title' => 'mismo titulo completo',
        'display_price' => 10000,
        'suggested_price' => 20000,
        'display_stock' => 7,
        'categories' => ['Hogar'],
        'warehouse' => 'Central',
        'observed_ts' => ASOF - 86400,
        'stage1_status' => 'apto',
    ];
}
$result = Bos::compute($sameRows, ASOF);
ck($result['manifest']['non_informative'] === ['O1', 'O2', 'O3', 'O4', 'C1', 'R2', 'R3']);
foreach ($result['rows'] as $row) {
    ck($row['indexes']['O'] === null && $row['index_reasons']['O'] === 'non_informative_all_components');
    ck($row['indexes']['R'] === null && $row['index_reasons']['R'] === 'non_informative_all_components');
    ck($row['indexes']['C'] === 77.78);
}

// Single row: every PR component is trivially zero-variance.
$single = Bos::compute([$sameRows[0]], ASOF);
ck($single['rows'][0]['indexes']['O'] === null && $single['rows'][0]['indexes']['R'] === null);
ck($single['manifest']['non_informative'] === ['O1', 'O2', 'O3', 'O4', 'C1', 'R2', 'R3']);
echo "NON_INFORMATIVE PASS\n";

// --- absolute components edge cases --------------------------------------------------------------
// C2: 0 counts as present (stock 0, prices 0 still present).
$zeroRow = $sameRows[0];
$zeroRow['display_stock'] = 0;
$zeroRow['display_price'] = 0;
$zeroRow['suggested_price'] = 0;
$zeroOut = Bos::compute([$zeroRow], ASOF)['rows'][0];
ck($zeroOut['components']['C2']['raw'] === 7 && $zeroOut['components']['C2']['score'] === 100.0);
ck($zeroOut['components']['C2']['detail']['missing_fields'] === []);

// C4: same sku AND same title within store -> dup = 1 + 1 = 2 -> 33.33.
$dupRows = [$sameRows[0], $sameRows[1]];
$dupRows[1]['sku'] = $dupRows[0]['sku'];
$dupOut = Bos::compute($dupRows, ASOF)['rows'];
ck($dupOut[0]['components']['C4']['raw'] === 2 && $dupOut[0]['components']['C4']['score'] === 33.33);
ck($dupOut[0]['components']['C4']['detail'] === ['dup' => 2, 'sku_group' => 2, 'title_group' => 2]);

// R2: missing warehouse counts as 0. Counts [0,2,2] -> PRinv 83.33 / 33.33.
$whRows = [$sameRows[0], $sameRows[1], $sameRows[2]];
$whRows[0]['warehouse'] = null;
$whRows[1]['warehouse'] = 'Central';
$whRows[2]['warehouse'] = 'Central';
$whRows[2]['title'] = 'otro titulo distinto';
$whRows[2]['sku'] = 'SKU-OTRO';
$whOut = Bos::compute($whRows, ASOF)['rows'];
ck($whOut[0]['components']['R2']['raw'] === 0 && $whOut[0]['components']['R2']['score'] === 83.33);
ck($whOut[1]['components']['R2']['raw'] === 2 && $whOut[1]['components']['R2']['score'] === 33.33);
echo "absolute components PASS\n";

// --- gates G1/G2 -----------------------------------------------------------------------------------
$gated = byId(Bos::compute(toyRows(), ASOF, ['confidence_floor' => 85, 'risk_ceiling' => 50])['rows']);
foreach (['A', 'B', 'C', 'D', 'E'] as $id) {
    ck($gated[$id]['gates']['G1'] === 'fail'); // C 80 / 80.6 < 85
}
ck($gated['A']['gates']['G2'] === 'pass' && $gated['B']['gates']['G2'] === 'pass');
ck($gated['C']['gates']['G2'] === 'fail' && $gated['E']['gates']['G2'] === 'fail');
ck($gated['D']['gates']['G2'] === 'pass');
ck($gated['A']['status_detail']['primary_class'] === 'insufficient_evidence');
ck($gated['C']['status_detail']['primary_class'] === 'insufficient_evidence'); // G1 precedes G2

$passing = byId(Bos::compute(toyRows(), ASOF, ['confidence_floor' => 79, 'risk_ceiling' => 40])['rows']);
ck($passing['A']['gates']['G1'] === 'pass' && $passing['A']['gates']['G2'] === 'pass');
ck($passing['C']['gates']['G2'] === 'fail' && $passing['E']['gates']['G2'] === 'fail');
ck($passing['C']['status_detail']['primary_class'] === 'high_risk_review');

// Alias keys F_C / F_R work; invalid floors are not configured.
$alias = byId(Bos::compute(toyRows(), ASOF, ['F_C' => 85])['rows']);
ck($alias['A']['gates']['G1'] === 'fail' && $alias['A']['gates']['G2'] === 'not_configured');
$invalidGate = Bos::compute(toyRows(), ASOF, ['confidence_floor' => 'high', 'risk_ceiling' => 1000]);
ck($invalidGate['manifest']['gates_configured'] === ['G1' => false, 'G2' => false]);

// R null with a configured ceiling -> G2 fail (cannot verify the ceiling).
$rows = toyRows();
$rows[0]['display_price'] = null;
$nullR = byId(Bos::compute($rows, ASOF, ['risk_ceiling' => 50])['rows']);
ck($nullR['A']['indexes']['R'] === null);
ck($nullR['A']['gates']['G2'] === 'fail');

// G0 passthrough variants: missing stage1_status -> false; bool eligible honoured.
$rows = toyRows();
unset($rows[0]['stage1_status']);
$rows[1]['stage1_status'] = 'en_observacion';
unset($rows[2]['stage1_status']);
$rows[2]['stage1_eligible'] = true;
$g0 = byId(Bos::compute($rows, ASOF)['rows']);
ck($g0['A']['gates']['G0'] === false);
ck($g0['B']['gates']['G0'] === false);
ck($g0['C']['gates']['G0'] === true); // bool fallback only when status absent
ck($g0['E']['gates']['G0'] === true);
echo "gates PASS\n";

// --- Pareto -------------------------------------------------------------------------------------------
function paretoRow(string $id, string $sku, string $ext, mixed $category, ?int $suggested, ?int $display, ?int $stock, bool $useCategories = true): array
{
    $row = [
        'identity' => $id,
        'external_id' => $ext,
        'sku' => $sku,
        'store' => 'Tienda uno',
        'title' => 'Titulo ' . $id,
        'display_price' => $display,
        'suggested_price' => $suggested,
        'display_stock' => $stock,
        'warehouse' => 'Central',
        'observed_ts' => ASOF - 3600,
    ];
    if ($useCategories) {
        $row['categories'] = is_array($category) ? $category : [$category];
    } else {
        $row['category'] = $category;
    }
    return $row;
}

$paretoRows = [
    paretoRow('p1', 'SKU-A', '1', [' Hogar '], 100000, 60000, 10),
    paretoRow('p2', 'SKU-B', '2', 'HOGAR', 100000, 80000, 5, false),
    paretoRow('p3', 'SKU-C', '3', ['hogar'], 50000, 40000, 20),
    paretoRow('p4', 'SKU-D', '4', ' hogar ', 100000, 60000, 10, false),
    // stock-unknown track (same stratum): never dominated by known rows.
    paretoRow('p5', 'SKU-E', '5', ['Hogar'], 100000, 90000, null),
    paretoRow('p6', 'SKU-F', '6', ['Hogar'], 100000, 50000, null),
    // unrankable
    paretoRow('p7', 'SKU-G', '7', ['Hogar'], 0, 0, 10),
    paretoRow('p8', 'SKU-H', '8', ['Hogar'], null, 10000, 10),
    paretoRow('p9', 'SKU-I', '9', ['Hogar'], 10000, null, null),
    paretoRow('p10', 'SKU-J', '10', [], 10000, 5000, 10),
    // chain stratum: jardin j1 > j2 > j3 in every objective.
    paretoRow('j1', 'SKU-J1', 'j1', ['Jardin'], 100000, 60000, 20),
    paretoRow('j2', 'SKU-J2', 'j2', ['Jardin'], 100000, 60000, 10),
    paretoRow('j3', 'SKU-J3', 'j3', ['Jardin'], 100000, 80000, 5),
];
$pareto = Bos::paretoLayers($paretoRows);
ck(array_keys($pareto) === ['layers', 'by_identity', 'manifest']);
$byIdP = $pareto['by_identity'];
// Known hogar: p1/p4 identical objectives (tie, same layer), p3 incomparable
// (stock 20 beats p1's 10), p2 dominated by p1/p4 only.
ck($byIdP['p1']['layer'] === 1 && $byIdP['p1']['dominated'] === false && $byIdP['p1']['stratum'] === 'hogar');
ck($byIdP['p4']['layer'] === 1);
ck($byIdP['p3']['layer'] === 1);
ck($byIdP['p2']['layer'] === 2 && $byIdP['p2']['dominated'] === true);
ck($byIdP['p1']['objectives']['amount'] === 40000);
ckFloat($byIdP['p1']['objectives']['ratio'], 0.4);
ck($byIdP['p3']['objectives']['stock'] === 20);
// Unknown hogar: p6 dominates p5; known-track rows cannot dominate either.
ck($byIdP['p6']['track'] === 'stock_unknown' && $byIdP['p6']['layer'] === 1);
ck($byIdP['p5']['track'] === 'stock_unknown' && $byIdP['p5']['layer'] === 2);
ck($byIdP['p5']['objectives']['stock'] === null);
// Unrankable rows.
ck($byIdP['p7']['layer'] === null && $byIdP['p7']['reason'] === 'suggested_not_positive');
ck($byIdP['p8']['layer'] === null && $byIdP['p8']['reason'] === 'suggested_price_missing');
ck($byIdP['p9']['layer'] === null && $byIdP['p9']['reason'] === 'display_price_missing_or_invalid');
ck($byIdP['p10']['layer'] === null && $byIdP['p10']['reason'] === 'category_missing' && $byIdP['p10']['stratum'] === '');
// Chain jardin.
ck($byIdP['j1']['layer'] === 1 && $byIdP['j2']['layer'] === 2 && $byIdP['j3']['layer'] === 3);
// Manifest.
$manifestP = $pareto['manifest'];
ck($manifestP['total'] === 13 && $manifestP['rankable'] === 9 && $manifestP['unrankable'] === 4);
ck($manifestP['strata']['hogar']['stock_known'] === ['rankable' => 4, 'unrankable' => 2, 'layers' => [1 => 3, 2 => 1], 'frontier_size' => 3]);
ck($manifestP['strata']['hogar']['stock_unknown']['layers'] === [1 => 1, 2 => 1]);
ck($manifestP['strata']['jardin']['stock_known']['layers'] === [1 => 1, 2 => 1, 3 => 1]);
// Deterministic processing order regardless of input shuffle.
$paretoShuffled = Bos::paretoLayers(array_reverse($paretoRows));
ck(array_column($paretoShuffled['layers'], 'identity') === array_column($pareto['layers'], 'identity'));
ck($paretoShuffled['by_identity'] === $pareto['by_identity']);

// Timing: 2000-row single stratum (worst-case O(n^2) per stratum here).
$bigRows = [];
for ($i = 0; $i < 2000; ++$i) {
    $bigRows[] = paretoRow('big-' . $i, 'SKU-BIG-' . $i, (string) $i, ['Big'], 100000, 100000 - $i, ($i * 37) % 2000);
}
$t0 = microtime(true);
$big = Bos::paretoLayers($bigRows);
$elapsed = microtime(true) - $t0;
ck($big['manifest']['rankable'] === 2000);
$layerSum = 0;
foreach ($big['manifest']['strata']['big']['stock_known']['layers'] as $count) {
    $layerSum += $count;
}
ck($layerSum === 2000);
ck($elapsed < 5.0);
echo "Pareto PASS (2000-row stratum in " . sprintf('%.3f', $elapsed) . "s)\n";

// --- queueOrder -------------------------------------------------------------------------------------
$queueRows = [
    ['identity' => 'r1', 'pareto_layer' => 2, 'indexes' => ['O' => 90.0, 'C' => 10.0, 'R' => 0.0], 'gates' => ['G0' => true], 'store' => 'B', 'external_id' => '2'],
    ['identity' => 'r2', 'pareto_layer' => 1, 'indexes' => ['O' => null, 'C' => 100.0, 'R' => 0.0], 'gates' => ['G0' => false], 'store' => 'A', 'external_id' => '9'],
    ['identity' => 'r3', 'pareto_layer' => 1, 'indexes' => ['O' => 50.0, 'C' => 90.0, 'R' => 20.0], 'gates' => ['G0' => true], 'store' => 'B', 'external_id' => '1'],
    ['identity' => 'r4', 'pareto_layer' => 1, 'indexes' => ['O' => 50.0, 'C' => 90.0, 'R' => 10.0], 'gates' => ['G0' => true], 'store' => 'B', 'external_id' => '0'],
    ['identity' => 'r5', 'pareto_layer' => 1, 'indexes' => ['O' => 50.0, 'C' => 80.0, 'R' => 0.0], 'gates' => ['G0' => true], 'store' => 'A', 'external_id' => '0'],
    ['identity' => 'r6', 'pareto_layer' => null, 'indexes' => ['O' => 100.0, 'C' => 100.0, 'R' => 0.0], 'gates' => ['G0' => false], 'store' => 'A', 'external_id' => '0'],
    ['identity' => 'r7', 'pareto_layer' => 1, 'indexes' => ['O' => 50.0, 'C' => 90.0, 'R' => 10.0], 'gates' => ['G0' => true], 'store' => 'A', 'external_id' => '9'],
];
$queue = Bos::queueOrder($queueRows);
ck(array_keys($queue) === ['ordered_identities', 'rows']);
// layer1: O50 group (C90 before C80; within C90 R asc then store asc) -> r7,r4,r3,r5;
// O null last in layer -> r2. Then layer2 r1, then layer null r6 (G0 never filters/sorts).
ck($queue['ordered_identities'] === ['r7', 'r4', 'r3', 'r5', 'r2', 'r1', 'r6']);
ck(Bos::queueOrder(array_reverse($queueRows))['ordered_identities'] === $queue['ordered_identities']);
ck(count($queue['rows']) === 7);
echo "queue order PASS\n";

// --- withParetoLayers + summarize integration ----------------------------------------------------------
$toyComputed = Bos::compute(toyRows(), ASOF);
$toyPareto = Bos::paretoLayers(toyRows());
$merged = Bos::withParetoLayers($toyComputed['rows'], $toyPareto);
$mergedById = byId($merged);
// Hogar: A dominates B and E; B vs E incomparable (stock). Jardin: C dominates D.
ck($mergedById['A']['pareto_layer'] === 1 && $mergedById['B']['pareto_layer'] === 2);
ck($mergedById['E']['pareto_layer'] === 2 && $mergedById['E']['pareto_dominated'] === true);
ck($mergedById['C']['pareto_layer'] === 1 && $mergedById['D']['pareto_layer'] === 2);
ck($mergedById['A']['layer'] === 1 && $mergedById['A']['stratum'] === 'hogar');
$toyQueue = Bos::queueOrder($merged);
ck($toyQueue['ordered_identities'] === ['C', 'A', 'D', 'E', 'B']);

$summary = Bos::summarize($merged);
ck(array_keys($summary) === ['total', 'gates', 'layers', 'index_availability']);
ck($summary['total'] === 5);
ck($summary['gates'] === ['G1_fail' => 0, 'G2_fail' => 0]); // gates not configured
ck($summary['index_availability'] === ['O' => 5, 'C' => 5, 'R' => 5]);
ck($summary['layers'] === ['hogar' => [1 => 1, 2 => 2], 'jardin' => [1 => 1, 2 => 1]]);

// summarize on manual records: exact shape, layer-null rows excluded from layers.
$manual = [
    ['identity' => 'm1', 'gates' => ['G1' => 'fail', 'G2' => 'pass'], 'indexes' => ['O' => 10.0, 'C' => null, 'R' => 5.0], 'stratum' => 'hogar', 'layer' => 1],
    ['identity' => 'm2', 'gates' => ['G1' => 'pass', 'G2' => 'fail'], 'indexes' => ['O' => null, 'C' => 20.0, 'R' => null], 'stratum' => 'hogar', 'layer' => 1],
    ['identity' => 'm3', 'gates' => ['G1' => 'pass', 'G2' => 'pass'], 'indexes' => ['O' => 30.0, 'C' => 30.0, 'R' => 30.0], 'stratum' => 'jardin', 'layer' => 2],
    ['identity' => 'm4', 'gates' => ['G1' => 'not_configured', 'G2' => 'not_configured'], 'indexes' => ['O' => null, 'C' => null, 'R' => null], 'stratum' => 'jardin', 'layer' => null],
    'ignored',
];
$manualSummary = Bos::summarize($manual);
ck($manualSummary === [
    'total' => 4,
    'gates' => ['G1_fail' => 1, 'G2_fail' => 1],
    'layers' => ['hogar' => [1 => 2], 'jardin' => [2 => 1]],
    'index_availability' => ['O' => 2, 'C' => 2, 'R' => 2],
]);

// Gated toy summary: C < 85 for all five; R > 50 for C and E.
$gatedMerged = Bos::withParetoLayers(
    Bos::compute(toyRows(), ASOF, ['confidence_floor' => 85, 'risk_ceiling' => 50])['rows'],
    $toyPareto
);
ck(Bos::summarize($gatedMerged)['gates'] === ['G1_fail' => 5, 'G2_fail' => 2]);
echo "merge/summarize PASS\n";

// --- empty population -------------------------------------------------------------------------------------
$empty = Bos::compute([], ASOF);
ck($empty['population'] === 0 && $empty['rows'] === []);
ck($empty['manifest']['non_informative'] === []);
ck(Bos::paretoLayers([])['manifest'] === ['total' => 0, 'rankable' => 0, 'unrankable' => 0, 'strata' => []]);
ck(Bos::queueOrder([]) === ['ordered_identities' => [], 'rows' => []]);
ck(Bos::summarize([]) === ['total' => 0, 'gates' => ['G1_fail' => 0, 'G2_fail' => 0], 'layers' => [], 'index_availability' => ['O' => 0, 'C' => 0, 'R' => 0]]);
echo "empty population PASS\n";

echo "Opportunity score PASS (" . $GLOBALS['ck_count'] . " assertions)\n";

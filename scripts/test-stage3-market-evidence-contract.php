<?php
declare(strict_types=1);

require __DIR__ . '/../wp-content/plugins/bakata-core/src/Intelligence/Stage3MarketEvidenceContract.php';

use Bakata\Core\Intelligence\Stage3MarketEvidenceContract as Evidence;

$GLOBALS['ck_count'] = 0;
function ck(bool $ok, string $message): void
{
    ++$GLOBALS['ck_count'];
    if (!$ok) {
        throw new RuntimeException('Assertion failed: ' . $message);
    }
}

$hash = static fn(string $hex): string => str_repeat($hex, 64);
$manifest = [
    'schema' => Evidence::SCHEMA,
    'manifest_id' => $hash('a'),
    'stage2_binding' => [
        'identity' => $hash('b'),
        'prequal_evaluation_id' => $hash('c'),
        'population_sha256' => $hash('d'),
        'stage2_config_sha256' => $hash('e'),
        'pareto_layer' => 1,
    ],
    'captured_on' => '2026-12-16',
    'operator_ref' => 'operator-a4',
    'sources' => [
        [
            'kind' => 'google_trends_ui',
            'source_ref' => 'gt-query-001',
            'raw_sha256' => $hash('f'),
            'captured_on' => '2026-12-16',
            'query_ref' => 'terms-colombia-001',
            'geo' => 'CO',
            'window_start' => '2025-12-16',
            'window_end' => '2026-12-16',
        ],
        [
            'kind' => 'meta_ads_library',
            'source_ref' => 'meta-sample-001',
            'raw_sha256' => $hash('1'),
            'captured_on' => '2026-12-16',
            'query_ref' => 'meta-product-001',
            'geo' => 'CO',
            'window_start' => null,
            'window_end' => null,
        ],
    ],
    'dimensions' => [],
    'relevance' => ['match' => 'unreviewed', 'reviewed_by' => null, 'reviewed_on' => null],
    'automated_queries' => false,
    'commercial_authorized' => false,
    'dispatch_authorized' => false,
    'publication_authorized' => false,
];
foreach (Evidence::DIMENSIONS as $dimension) {
    $manifest['dimensions'][$dimension] = [
        'status' => $dimension === 'demand' ? 'reviewed' : 'not_started',
        'finding' => $dimension === 'demand' ? 'rising' : 'unknown',
        'evidence_refs' => $dimension === 'demand' ? ['gt-query-001'] : [],
        'notes' => '',
    ];
}
$valid = Evidence::validate($manifest, '2026-12-16');
ck(is_array($valid), 'manual manifest validates');
ck(Evidence::priorityBand(1) === 'pareto_1_first', 'layer 1 is first priority');
ck(Evidence::priorityBand(13) === 'remaining_candidate', 'other layers remain candidates');
ck(Evidence::queueMetadata(2)['excluded'] === false, 'non-layer-1 candidates are not excluded');
ck(strlen(Evidence::digest($valid)) === 64, 'validated manifest has stable digest');
$projection = Evidence::project($valid);
ck($projection['identity'] === $manifest['stage2_binding']['identity'] && $projection['pareto_layer'] === 1, 'projection carries the stage-2 binding');
ck($projection['priority_band'] === 'pareto_1_first' && $projection['commercial_authorization'] === 'no', 'projection is prioritized and unauthorized');
ck($projection['manifest_sha256'] === Evidence::digest($valid), 'projection exposes the manifest hash as provenance');
ck(count($projection['dimensions']) === 7, 'projection keeps all seven dimensions');
ck($projection['dimensions']['demand']['state'] === 'pendiente' && $projection['dimensions']['demand']['source_labels'] === ['Google Trends web UI'], 'unreviewed relevance degrades reviewed demand but keeps its source');
ck($projection['dimensions']['demand']['cta'] === ['mecanismo' => 'humano', 'url' => 'https://trends.google.com/'], 'external manual source offers a human CTA');
ck($projection['dimensions']['trends']['state'] === 'pendiente' && $projection['dimensions']['trends']['cta'] === ['mecanismo' => 'ninguno', 'url' => null], 'not-started dimension stays pending without CTA');
ck(Evidence::projectBatch([$valid]) === [$manifest['stage2_binding']['identity'] => $projection], 'batch projection is keyed by identity');
$threw = false;
try {
    Evidence::projectBatch([$valid, $valid]);
} catch (\InvalidArgumentException) {
    $threw = true;
}
ck($threw, 'duplicate identity in a batch is rejected');
$threw = false;
try {
    Evidence::ctaForSource('unknown_source');
} catch (\InvalidArgumentException) {
    $threw = true;
}
ck($threw, 'unknown source has no CTA');
ck(count(Evidence::sourceCatalog()) === 9, 'authorized source catalog is explicit and bounded');
ck(Evidence::sourceCatalog()['google_trends_rss']['mode'] === 'official_public_feed', 'Trends RSS is an official public feed');
ck(Evidence::sourceCatalog()['mercado_libre_api']['mode'] === 'official_api', 'Mercado Libre API is an official API source');
ck(Evidence::sourceCatalog()['tiktok_discovery_api']['mode'] === 'official_api', 'TikTok Discovery is an official API source');

// digest() must be total over anything validate() accepted: the manifest
// date bounds its sources, even when the caller passed a later asOf.
$earlier = $manifest;
$earlier['captured_on'] = '2026-06-01';
$earlier['sources'][0]['captured_on'] = '2026-06-01';
$earlier['sources'][0]['window_start'] = '2025-06-01';
$earlier['sources'][0]['window_end'] = '2026-06-01';
$earlier['sources'][1]['captured_on'] = '2026-06-01';
$earlierValid = Evidence::validate($earlier, '2026-12-16');
ck(is_array($earlierValid), 'manifest dated earlier than asOf validates');
ck(strlen(Evidence::digest($earlierValid)) === 64, 'digest is total for a validated manifest with an earlier date');

$bad = $manifest;
$bad['sources'][0]['captured_on'] = '2026-12-17';
ck(Evidence::validate($bad, '2026-12-20') === null, 'source captured after the manifest date is rejected');
$bad = $manifest;
$bad['sources'][0]['window_end'] = '2027-01-01';
ck(Evidence::validate($bad, '2026-12-16') === null, 'window ending after capture is rejected');
$bad = $manifest;
$bad['sources'][1]['source_ref'] = $manifest['sources'][0]['source_ref'];
ck(Evidence::validate($bad, '2026-12-16') === null, 'source_ref is unique across source kinds');
$bad = $manifest;
$bad['relevance'] = ['match' => 'exact', 'reviewed_by' => null, 'reviewed_on' => null];
ck(Evidence::validate($bad, '2026-12-16') === null, 'a reviewed relevance requires its reviewer');
$bad = $manifest;
$bad['relevance'] = ['match' => 'probable', 'reviewed_by' => 'operator-a4', 'reviewed_on' => '2026-12-17'];
ck(Evidence::validate($bad, '2026-12-17') === null, 'relevance review cannot postdate the capture');
$bad = $manifest;
$bad['relevance'] = ['match' => 'unreviewed', 'reviewed_by' => 'operator-a4', 'reviewed_on' => null];
ck(Evidence::validate($bad, '2026-12-16') === null, 'unreviewed relevance carries no reviewer');
$reviewed = $manifest;
$reviewed['relevance'] = ['match' => 'exact', 'reviewed_by' => 'operator-a4', 'reviewed_on' => '2026-12-16'];
ck(Evidence::validate($reviewed, '2026-12-16')['relevance']['match'] === 'exact', 'reviewed relevance is accepted');
ck(Evidence::project(Evidence::validate($reviewed, '2026-12-16'))['relevance']['match'] === 'exact', 'projection exposes the relevance state');
$bad = $manifest;
$bad['automated_queries'] = true;
ck(Evidence::validate($bad, '2026-12-16') === null, 'automated queries are rejected');
$bad = $manifest;
$bad['dimensions']['demand']['evidence_refs'] = [];
ck(Evidence::validate($bad, '2026-12-16') === null, 'reviewed dimension requires evidence reference');
$bad = $manifest;
$bad['sources'][0]['captured_on'] = '2026-12-17';
ck(Evidence::validate($bad, '2026-12-16') === null, 'future source snapshot is rejected');
$bad = $manifest;
$bad['sources'][1]['kind'] = 'unknown_source';
ck(Evidence::validate($bad, '2026-12-16') === null, 'unapproved source is rejected');
$bad = $manifest;
$bad['dimensions']['demand']['evidence_refs'] = ['unknown-ref'];
ck(Evidence::validate($bad, '2026-12-16') === null, 'dimension cannot cite an unbound artifact');

// --- worksheet: queue export keeps every layer, blanks stay honest --------------
$queueRow = static fn(string $identityHex, int $layer): array => [
    'identity' => str_repeat($identityHex, 64),
    'prequal_evaluation_id' => $hash('c'),
    'population_sha256' => $hash('d'),
    'stage2_config_sha256' => $hash('e'),
    'pareto_layer' => $layer,
];
$worksheet = Evidence::worksheet([$queueRow('1', 1), $queueRow('2', 3)], '2026-12-16', 'operator-a4');
ck($worksheet['schema'] === Evidence::WORKSHEET_SCHEMA, 'worksheet carries its own schema');
ck($worksheet['entry_count'] === 2, 'worksheet includes every queue row');
ck($worksheet['priority'] === ['pareto_1_first' => 1, 'remaining_candidate' => 1], 'layer 1 is prioritized without excluding layer 3');
ck($worksheet['entries'][1]['priority_band'] === 'remaining_candidate', 'non-layer-1 band is explicit');
foreach (Evidence::DIMENSIONS as $dimension) {
    ck($worksheet['entries'][0]['dimensions'][$dimension] === ['status' => 'not_started', 'finding' => 'unknown', 'evidence_refs' => [], 'notes' => ''], 'worksheet invents no finding for ' . $dimension);
}
ck(Evidence::manifestFromEntry($worksheet['entries'][0]) === null, 'blank template never emits a reviewed manifest');
ck(Evidence::suggestManifestId($worksheet['entries'][0]['stage2_binding'], '2026-12-16', 'operator-a4') === Evidence::suggestManifestId($worksheet['entries'][0]['stage2_binding'], '2026-12-16', 'operator-a4'), 'manifest id is deterministic');
$filtered = Evidence::worksheet([$queueRow('1', 1)], '2026-12-16', 'operator-a4', 1);
ck($filtered['queue_filter'] === ['pareto_layer' => 1], 'a filtered export records its queue filter');
ck(Evidence::worksheet([$queueRow('1', 1)], '2026-12-16', 'operator-a4')['queue_filter'] === null, 'an unfiltered export records no filter');
$withUnrankable = Evidence::worksheet([$queueRow('1', 1), ['pareto_layer' => null]], '2026-12-16', 'operator-a4');
ck($withUnrankable['entry_count'] === 1 && $withUnrankable['unrankable_skipped'] === 1, 'unrankable rows are skipped and reported, not fatal');
$threw = false;
try {
    Evidence::worksheet([['identity' => $hash('b'), 'prequal_evaluation_id' => $hash('c'), 'population_sha256' => $hash('d'), 'stage2_config_sha256' => $hash('e'), 'pareto_layer' => '01']], '2026-12-16', 'operator-a4');
} catch (\InvalidArgumentException) {
    $threw = true;
}
ck($threw, 'non-canonical layer strings are rejected');
$completed = $worksheet['entries'][0];
$completed['sources'] = [$manifest['sources'][0]];
$completed['dimensions']['demand'] = ['status' => 'reviewed', 'finding' => 'rising', 'evidence_refs' => ['gt-query-001'], 'notes' => 'Interés relativo revisado.'];
$completedManifest = Evidence::manifestFromEntry($completed);
ck(is_array($completedManifest) && strlen(Evidence::digest($completedManifest)) === 64, 'completed entry assembles a digestible manifest');
$threw = false;
try {
    Evidence::worksheet([$queueRow('1', 1), $queueRow('1', 2)], '2026-12-16', 'operator-a4');
} catch (\InvalidArgumentException) {
    $threw = true;
}
ck($threw, 'duplicate identity is rejected');

// --- worksheet read contract: manifests, pending and rejected are distinct -------
$readWorksheet = Evidence::worksheet([$queueRow('1', 1), $queueRow('2', 2), $queueRow('3', 3)], '2026-12-16', 'operator-a4');
$readWorksheet['entries'][0] = $completed; // complete entry
$readWorksheet['entries'][2]['sources'] = [$manifest['sources'][0]];
$readWorksheet['entries'][2]['dimensions']['demand'] = ['status' => 'reviewed', 'finding' => 'rising', 'evidence_refs' => ['unknown-ref'], 'notes' => ''];
$read = Evidence::manifestsFromWorksheet($readWorksheet, '2026-12-16');
ck(array_keys($read['manifests']) === [$readWorksheet['entries'][0]['stage2_binding']['identity']], 'read contract returns the completed manifest');
ck($read['pending'] === [$readWorksheet['entries'][1]['stage2_binding']['identity']], 'blank entry is pending, not fabricated');
ck($read['rejected'] === [$readWorksheet['entries'][2]['stage2_binding']['identity']], 'entry claiming evidence but invalid is rejected visibly');
$threw = false;
try {
    Evidence::manifestsFromWorksheet(['schema' => 'wrong', 'entries' => []], '2026-12-16');
} catch (\InvalidArgumentException) {
    $threw = true;
}
ck($threw, 'invalid worksheet schema is rejected');
$threw = false;
try {
    Evidence::manifestsFromWorksheet($readWorksheet, '2026-12-15');
} catch (\InvalidArgumentException) {
    $threw = true;
}
ck($threw, 'a worksheet dated after the reference day is rejected');

// --- hardening from the independent review ---------------------------------------
// Numeric references must survive a validate -> digest round trip as strings.
$numeric = $manifest;
$numeric['sources'][0]['source_ref'] = '123';
$numeric['dimensions']['demand']['evidence_refs'] = ['123'];
$numericValid = Evidence::validate($numeric, '2026-12-16');
ck(is_array($numericValid) && $numericValid['dimensions']['demand']['evidence_refs'] === ['123'], 'numeric evidence references stay strings');
ck(strlen(Evidence::digest($numericValid)) === 64, 'a numeric-reference manifest stays digestible');
// Invalid UTF-8 in free notes would make the digest unencodable.
$badUtf8 = $manifest;
$badUtf8['dimensions']['demand']['notes'] = "bad\xFFnote";
ck(Evidence::validate($badUtf8, '2026-12-16') === null, 'invalid UTF-8 notes are rejected');
// A filter that its rows do not honour cannot be recorded.
$threw = false;
try {
    Evidence::worksheet([$queueRow('1', 3)], '2026-12-16', 'operator-a4', 1);
} catch (\InvalidArgumentException) {
    $threw = true;
}
ck($threw, 'worksheet filter must match every exported row');
// Reviewed external demand cannot rest only on internal sources.
$internalOnly = $manifest;
$internalOnly['sources'][0]['kind'] = 'stored_catalog';
$internalOnly['sources'][0]['query_ref'] = null;
ck(Evidence::validate($internalOnly, '2026-12-16') === null, 'reviewed demand needs an external source');
// Relevance gates the displayed state of a reviewed dimension.
$projectionUnreviewed = Evidence::project($valid);
ck($projectionUnreviewed['dimensions']['demand']['state'] === 'pendiente', 'unreviewed relevance degrades a reviewed dimension');
$relevant = $manifest;
$relevant['relevance'] = ['match' => 'exact', 'reviewed_by' => 'operator-a4', 'reviewed_on' => '2026-12-16'];
ck(Evidence::project(Evidence::validate($relevant, '2026-12-16'))['dimensions']['demand']['state'] === 'con_evidencia', 'confirmed relevance keeps the evidence state');
foreach ([0, -1] as $badLayer) {
    $threw = false;
    try {
        Evidence::worksheet([$queueRow('3', $badLayer)], '2026-12-16', 'operator-a4');
    } catch (\InvalidArgumentException) {
        $threw = true;
    }
    ck($threw, 'layer ' . $badLayer . ' is rejected');
}

echo 'Stage-3 market evidence contract PASS (' . $GLOBALS['ck_count'] . " assertions)\n";

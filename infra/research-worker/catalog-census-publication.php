<?php
declare(strict_types=1);
// Local application-only adapter inside an existing isolated WordPress CLI.
// Reads reviewed page projections on stdin. No supplier/client identity here.
define('WP_USE_THEMES', false);
define('DOING_CRON', true);
$_SERVER['HTTP_HOST'] = 'bakata.store';
$_SERVER['HTTPS'] = 'on';
$_SERVER['REQUEST_METHOD'] = 'GET';
require '/var/www/html/wp-load.php';
require_once ABSPATH.'wp-admin/includes/template.php';
$mode = $argc === 2 ? $argv[1] : '';
if (!in_array($mode, ['publish', 'verify', 'status'], true)) {
    throw new RuntimeException('Explicit publication mode required.');
}
wp_set_current_user(1);
if (!current_user_can('manage_options')) {
    throw new RuntimeException('Application capability denied.');
}
$class = 'Bakata\\Core\\Intelligence\\VisibleCatalogPanel';
$raw = $mode === 'status' ? stream_get_contents(STDIN, 65537) : stream_get_contents(STDIN);
if (!is_string($raw) || $raw === '') {
    throw new RuntimeException('Bounded input required.');
}
if ($mode === 'status' && strlen($raw) > 65536) {
    throw new RuntimeException('Bounded input required.');
}
if ($mode === 'status') {
    $now = time();
    $status = $class::decodeStatus($raw, $now);
    echo json_encode($class::storeStatus($status, $now), JSON_THROW_ON_ERROR);
    exit(0);
}
$input = json_decode($raw, true, 8, JSON_THROW_ON_ERROR);
if (!is_array($input) || array_keys($input) !== ['pages', 'pageHashes']) {
    throw new RuntimeException('Exact publication input required.');
}
$decoded = [];
$seen = [];
foreach ($input['pages'] as $frame) {
    foreach ($class::decode(json_encode($frame, JSON_THROW_ON_ERROR|JSON_UNESCAPED_UNICODE), time()) as $row) {
        if (isset($seen[$row['identity'].'#'.$row['observed_at']])) {
            throw new RuntimeException('Duplicate observation projection.');
        }
        $seen[$row['identity'].'#'.$row['observed_at']] = true;
        $decoded[] = $row;
    }
}
if (!$decoded || count($input['pageHashes']) !== count($input['pages'])
    || count(array_unique($input['pageHashes'], SORT_STRING)) !== count($input['pageHashes'])
    || array_filter($input['pageHashes'], static fn($sha): bool =>
        !is_string($sha) || preg_match('/\A[a-f0-9]{64}\z/D', $sha) !== 1)) {
    throw new RuntimeException('Empty or ambiguous publication.');
}
$total = count($decoded);
$allLatest = [];
if ($mode !== 'verify') {
    foreach ($decoded as $row) {
        $latest = $class::observedLatest($row['identity']);
        if ($latest !== null && $latest['observed_at'] >= $row['observed_at']) {
            throw new RuntimeException('Not a strictly new observation; read-only reconciliation required.');
        }
    }
    $persisted = $class::persist($decoded, 1);
    if ($persisted['inserted'] !== $total || $persisted['replayed'] !== 0) {
        throw new RuntimeException('Publication is not exact; do not repeat persist automatically.');
    }
}
foreach ($decoded as $row) {
    $stored = $class::observedLatest($row['identity']);
    if (!$stored || $stored['observed_at'] !== $row['observed_at'] || !hash_equals($stored['digest'], $row['digest'])) {
        throw new RuntimeException('Observation readback mismatch.');
    }
    $allLatest[$row['identity']] = $stored;
}
$summary = $class::summary();
// Bounded UI check (Sol C-2): the exact per-batch readback above is the
// publication proof; render only each batch identity's filtered cards view
// instead of the whole catalog, so window time does not scale with ~10k rows.
$renderHashes = [];
$byIdentity = [];
foreach ($decoded as $row) {
    $byIdentity[$row['identity']][] = $row;
}
foreach ($byIdentity as $identity => $rows) {
    $storedProduct = json_decode($allLatest[$identity]['payload'], true, 8, JSON_THROW_ON_ERROR);
    $externalId = $storedProduct['external_id'] ?? null;
    if (!is_string($externalId) || $externalId === '') {
        throw new RuntimeException('Product missing from actual Intelligence renderer.');
    }
    $_GET = ['page' => 'bakata-visible-catalog', 'bk_view' => 'cards', 'bk_q' => $externalId, 'bk_page' => '1'];
    ob_start();
    $class::render();
    $fragment = ob_get_clean();
    $renderHashes[] = hash('sha256', $fragment);
    foreach ($rows as $row) {
        $product = json_decode($row['payload'], true, 8, JSON_THROW_ON_ERROR);
        if (!str_contains($fragment, esc_html($product['title'])) || !str_contains($fragment, $row['identity'])) {
            throw new RuntimeException('Product missing from actual Intelligence renderer.');
        }
    }
}
echo json_encode([
    'state' => 'intelligence-verified',
    'products' => $total,
    'identityReadbacks' => count($allLatest),
    'summary' => $summary,
    'rendered_page_sha256' => $renderHashes,
], JSON_THROW_ON_ERROR);

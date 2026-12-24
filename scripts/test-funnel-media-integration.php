<?php
declare(strict_types=1);
/* Offline integration harness: FunnelPanel::productImages() ->
 * apply_filters('bakata_funnel_product_images') -> the REAL
 * VisibleCatalogMedia::funnelFilter() -> funnelImages() -> fake-$wpdb media
 * sidecar -> fake local attachments. No WordPress, network, host or real data.
 * The fixture apply_filters() dispatches only to callbacks registered through
 * the fixture add_filter() (i.e. VisibleCatalogMedia::register()); it never
 * returns $GLOBALS fake images like the product-first presentation test. */

if (!defined('ARRAY_A')) define('ARRAY_A', 'ARRAY_A');
if (!defined('DB_NAME')) define('DB_NAME', 'media_fixture');

$GLOBALS['bk_assertions'] = 0;
function check(bool $ok, string $label): void
{
    ++$GLOBALS['bk_assertions'];
    if (!$ok) throw new RuntimeException('Assertion failed: ' . $label);
}
function section(string $label): void
{
    echo $label . ' (' . $GLOBALS['bk_assertions'] . " assertions so far)\n";
}

/* --- WordPress stubs reused from scripts/test-funnel-product-first.php --- */
function esc_html(string $value): string { return htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'); }
function esc_attr(string $value): string { return esc_html($value); }
function esc_url(string $value): string { return $value; }
function sanitize_text_field(string $value): string { return trim(strip_tags($value)); }
function wp_unslash(mixed $value): mixed { return $value; }
function sanitize_key(string $value): string { return strtolower((string) preg_replace('/[^a-z0-9_\-]/i', '', $value)); }
function admin_url(string $path = ''): string { return 'https://example.test/wp-admin/' . $path; }
function home_url(string $path = ''): string { return 'https://example.test' . $path; }
function wp_parse_url(string $url, int $component = -1): mixed { return parse_url($url, $component); }
function add_query_arg(array $args, string $url): string
{
    $parts = parse_url($url);
    $query = [];
    if (isset($parts['query'])) parse_str((string) $parts['query'], $query);
    foreach ($args as $key => $value) {
        if ($value === null) unset($query[$key]);
        else $query[$key] = $value;
    }
    $base = ($parts['scheme'] ?? 'https') . '://' . ($parts['host'] ?? 'example.test') . ($parts['path'] ?? '/');
    return $base . ($query ? '?' . http_build_query($query) : '');
}
/* Attachment-ID -> local site URL. FunnelPanel::productImageRef() only
 * accepts a numeric ref through wp_get_attachment_image_url(); this stub
 * maps seeded fixture IDs to deterministic same-host URLs (no $wpdb query). */
$GLOBALS['bk_known_attachment_ids'] = [];
$GLOBALS['bk_attachment_url_calls'] = [];
function wp_get_attachment_image_url(int $id, string $size = ''): string|false
{
    $GLOBALS['bk_attachment_url_calls'][] = [$id, $size];
    return isset($GLOBALS['bk_known_attachment_ids'][$id])
        ? 'https://example.test/wp-content/uploads/fixture-' . $id . '.jpg'
        : false;
}

/* --- Option + filter fixtures (pattern from test-visible-catalog-media.php,
 *     dispatching to the callbacks registered by VisibleCatalogMedia) --- */
$GLOBALS['bk_options'] = [];
function get_option($key, $default = false) { return array_key_exists($key, $GLOBALS['bk_options']) ? $GLOBALS['bk_options'][$key] : $default; }
function update_option($key, $value, $autoload = null) { $GLOBALS['bk_options'][$key] = $value; return true; }

$GLOBALS['bk_filters'] = [];
$GLOBALS['bk_filter_apply_calls'] = 0;
$GLOBALS['bk_last_filter_identities'] = null;
$GLOBALS['bk_last_raw_result'] = null;
function add_filter($hook, $callback, $priority = 10, $acceptedArgs = 1)
{
    $GLOBALS['bk_filters'][(string) $hook][] = [
        'callback' => $callback, 'priority' => $priority, 'accepted_args' => $acceptedArgs,
    ];
    return true;
}
function apply_filters(string $tag, mixed $value, mixed ...$args): mixed
{
    ++$GLOBALS['bk_filter_apply_calls'];
    if ($tag === 'bakata_funnel_product_images') {
        $GLOBALS['bk_last_filter_identities'] = $args[0] ?? null;
    }
    $callbacks = $GLOBALS['bk_filters'][$tag] ?? [];
    usort($callbacks, static fn($a, $b) => ((int) $a['priority']) <=> ((int) $b['priority']));
    foreach ($callbacks as $entry) {
        $extra = array_slice($args, 0, max(0, (int) $entry['accepted_args'] - 1));
        $value = call_user_func($entry['callback'], $value, ...$extra);
    }
    if ($tag === 'bakata_funnel_product_images') {
        $GLOBALS['bk_last_raw_result'] = $value;
    }
    return $value;
}

/* --- Fake $wpdb: copied pattern from test-visible-catalog-media.php, plus
 *     an exact SHOW TABLES counter and a counter reset for measured calls. --- */
final class FunnelMediaFakeWpdb
{
    public string $prefix = 'wp_';
    public string $posts = 'wp_posts';
    public string $postmeta = 'wp_postmeta';
    public string $last_error = '';
    public array $observations = [];
    public array $references = [];
    public array $campaigns = [];
    public array $postRows = [];
    public array $postmetaRows = [];
    public int $attachmentQueries = 0;
    public int $joinQueries = 0;
    public int $showTablesQueries = 0;
    public array $tables = [];
    public array $locks = [];
    public int $lockAttempts = 0;
    public ?int $failLockAt = null;
    public ?int $forcedRows = null;
    public ?int $forcedBytes = null;
    public bool $failJoin = false;
    public $onInsert = null;
    private ?array $snapshot = null;

    public function resetCounters(): void
    {
        $this->joinQueries = 0;
        $this->attachmentQueries = 0;
        $this->showTablesQueries = 0;
    }
    public function suppress_errors(bool $suppress = true): bool { return false; }
    public function esc_like($value): string { return addcslashes((string) $value, '%_\\'); }
    public function get_charset_collate(): string { return 'DEFAULT CHARSET=utf8mb4'; }
    public function prepare($query, ...$args)
    {
        $i = 0;
        return preg_replace_callback('/%[sd]/', static function ($m) use (&$i, $args) {
            $a = $args[$i++] ?? '';
            return $m[0] === '%d' ? (string) (int) $a : "'" . (string) $a . "'";
        }, (string) $query);
    }
    private function campaignArg(string $q): ?string
    {
        return preg_match("/campaign_id='([a-f0-9]{64})'/", $q, $m) === 1 ? $m[1] : null;
    }
    private function identityArg(string $q): ?string
    {
        return preg_match("/identity='([a-f0-9]{64})'/", $q, $m) === 1 ? $m[1] : null;
    }
    private function latestObservations(): array
    {
        $latest = [];
        foreach ($this->observations as $row) {
            $id = $row['identity'];
            if (!isset($latest[$id]) || $row['observed_at'] > $latest[$id]['observed_at']) $latest[$id] = $row;
        }
        ksort($latest);
        return $latest;
    }
    public function get_var($query = null)
    {
        $this->last_error = ''; $q = (string) $query;
        if (str_contains($q, 'GET_LOCK')) {
            ++$this->lockAttempts;
            if ($this->failLockAt === $this->lockAttempts) return '0';
            if (preg_match("/GET_LOCK\\('([^']+)'/", $q, $m) !== 1) return '0';
            if (isset($this->locks[$m[1]])) return '0';
            $this->locks[$m[1]] = true; return '1';
        }
        if (str_contains($q, 'RELEASE_LOCK')) {
            if (preg_match("/RELEASE_LOCK\\('([^']+)'/", $q, $m) === 1) unset($this->locks[$m[1]]);
            return '1';
        }
        if (str_contains($q, 'SHOW TABLES LIKE')) {
            ++$this->showTablesQueries;
            if (preg_match("/LIKE '([^']+)'/", $q, $m) !== 1) return null;
            $name = str_replace('\\_', '_', $m[1]);
            return isset($this->tables[$name]) ? $name : null;
        }
        if (str_contains($q, 'JSON_VALUE') && str_contains($q, 'c.source_observed_at')) {
            $latest = [];
            foreach ($this->observations as $o) {
                $id = $o['identity'];
                if (!isset($latest[$id]) || $o['observed_at'] > $latest[$id]['observed_at']) $latest[$id] = $o;
            }
            $bound = 0;
            foreach ($this->campaigns as $c) {
                $l = $latest[$c['identity']] ?? null;
                if ($l === null || $l['observed_at'] !== $c['source_observed_at']) continue;
                $payload = json_decode($l['payload'], true);
                if (($payload['supplier_store_id'] ?? null) === $c['supplier_store_id']) ++$bound;
            }
            return (string) $bound;
        }
        if (preg_match('/SELECT COUNT\(\*\) FROM `([^`]+)`\z/', $q, $m) === 1) {
            return (string) (str_ends_with($m[1], '_campaign') ? count($this->campaigns) : count($this->references));
        }
        if (preg_match('/SELECT COUNT\(\*\) FROM `([^`]+)` WHERE campaign_id=\'([a-f0-9]{64})\'( AND ignored=1)?/', $q, $m) === 1) {
            $rows = str_ends_with($m[1], '_campaign') ? $this->campaigns : $this->references;
            $onlyIgnored = ($m[3] ?? '') !== '';
            return (string) count(array_filter($rows, static fn($r) => $r['campaign_id'] === $m[2]
                && (!$onlyIgnored || (int) $r['ignored'] === 1)));
        }
        return null;
    }
    public function get_row($query, $output = null)
    {
        $this->last_error = ''; $q = (string) $query;
        if (str_contains($q, 'SHA2(CONCAT_WS')) {
            $latest = $this->latestObservations(); $sum = 0;
            foreach ($latest as $row) $sum += hexdec(substr(hash('sha256', $row['identity'] . ':' . $row['observed_at'] . ':' . $row['digest']), 0, 16));
            return ['n' => (string) count($latest), 'd' => (string) count($latest), 'h' => (string) $sum];
        }
        if (str_contains($q, 'ORDER BY observed_at DESC LIMIT 1')) {
            $identity = $this->identityArg($q); $latest = null;
            foreach ($this->observations as $row) {
                if ($row['identity'] !== $identity) continue;
                if ($latest === null || $row['observed_at'] > $latest['observed_at']) $latest = $row;
            }
            return $latest === null ? null : ['identity' => $latest['identity'], 'observed_at' => $latest['observed_at'],
                'payload' => $latest['payload'], 'digest' => $latest['digest']];
        }
        if (str_contains($q, 'COALESCE(SUM(OCTET_LENGTH(url)),0) b')) {
            $campaign = $this->campaignArg($q); $identity = $this->identityArg($q);
            $rows = array_filter($this->references, static fn($r) => ($campaign === null || $r['campaign_id'] === $campaign)
                && ($identity === null || $r['identity'] === $identity));
            if ($campaign === null && $this->forcedRows !== null) {
                $campaigns = count($this->campaigns);
                return ['n' => (string) ($this->forcedRows + $campaigns),
                    'b' => (string) ($this->forcedBytes + Media::CAMPAIGN_ROW_BYTES * $campaigns)];
            }
            return ['n' => (string) count($rows), 'b' => (string) array_sum(array_map(static fn($r) => strlen($r['url']), $rows))];
        }
        if (str_contains($q, 'SELECT state,refs_count,bytes,truncated,truncation_reason,detail_digest,detail_at,ignored')) {
            $campaign = $this->campaignArg($q); $identity = $this->identityArg($q);
            foreach ($this->campaigns as $row) if ($row['campaign_id'] === $campaign && $row['identity'] === $identity) {
                return ['state' => $row['state'], 'refs_count' => (string) $row['refs_count'], 'bytes' => (string) $row['bytes'],
                    'truncated' => (string) $row['truncated'], 'truncation_reason' => $row['truncation_reason'],
                    'detail_digest' => $row['detail_digest'], 'detail_at' => $row['detail_at'], 'ignored' => (string) $row['ignored']];
            }
            return null;
        }
        if (str_contains($q, 'SELECT media_schema,supplier_store_id,state,request_digest,parked,detail_digest,ignored')) {
            $campaign = $this->campaignArg($q); $identity = $this->identityArg($q);
            foreach ($this->campaigns as $row) if ($row['campaign_id'] === $campaign && $row['identity'] === $identity)
                return ['media_schema' => $row['media_schema'], 'supplier_store_id' => $row['supplier_store_id'],
                    'state' => $row['state'], 'request_digest' => $row['request_digest'],
                    'parked' => (string) $row['parked'], 'detail_digest' => $row['detail_digest'],
                    'ignored' => (string) $row['ignored']];
            return null;
        }
        if (str_contains($q, 'SELECT state,ignored FROM')) {
            $campaign = $this->campaignArg($q); $identity = $this->identityArg($q);
            foreach ($this->campaigns as $row) if ($row['campaign_id'] === $campaign && $row['identity'] === $identity)
                return ['state' => $row['state'], 'ignored' => (string) $row['ignored']];
            return null;
        }
        if (str_contains($q, 'SELECT state,request_digest FROM')) {
            $campaign = $this->campaignArg($q); $identity = $this->identityArg($q);
            foreach ($this->campaigns as $row) if ($row['campaign_id'] === $campaign && $row['identity'] === $identity)
                return ['state' => $row['state'], 'request_digest' => $row['request_digest']];
            return null;
        }
        return null;
    }
    public function get_results($query, $output = null)
    {
        $this->last_error = ''; $q = (string) $query;
        if (str_contains($q, '_bakata_dropi_photo_key') && str_contains($q, 'pm.meta_value IN')) {
            ++$this->attachmentQueries;
            if (preg_match("/pm.meta_value IN \\(([^)]*)\\)/", $q, $m) !== 1) return [];
            preg_match_all("/'([a-f0-9]{64})'/", $m[1], $h);
            $hashes = array_fill_keys($h[1], true);
            $rows = [];
            foreach ($this->postmetaRows as $meta) {
                if (($meta['meta_key'] ?? null) !== '_bakata_dropi_photo_key'
                    || !isset($hashes[$meta['meta_value'] ?? ''])) continue;
                $post = $this->postRows[$meta['post_id']] ?? null;
                if (!is_array($post)) continue;
                $rows[] = ['photo_key' => $meta['meta_value'], 'attachment_id' => (string) $post['ID'],
                    'post_type' => $post['post_type'], 'post_status' => $post['post_status'],
                    'post_mime_type' => $post['post_mime_type']];
            }
            usort($rows, static fn($a, $b) => (int) $a['attachment_id'] <=> (int) $b['attachment_id']);
            return $rows;
        }
        if (str_contains($q, 'LEFT JOIN')) {
            if ($this->failJoin) throw new RuntimeException('fixture join failure');
            ++$this->joinQueries;
            preg_match_all("/'([a-f0-9]{64})'/", $q, $m);
            $campaign = $m[1][0] ?? null; $ids = array_slice($m[1], 1);
            $latest = [];
            foreach ($this->observations as $o) {
                $id = $o['identity'];
                if (!isset($latest[$id]) || $o['observed_at'] > $latest[$id]['observed_at']) $latest[$id] = $o;
            }
            $rows = [];
            foreach ($this->campaigns as $c) {
                if ($c['campaign_id'] !== $campaign || (int) $c['ignored'] !== 0 || !in_array($c['identity'], $ids, true)) continue;
                $l = $latest[$c['identity']] ?? null;
                if ($l === null || $l['observed_at'] !== $c['source_observed_at']) continue;
                $refs = array_values(array_filter($this->references, static fn($r) => $r['campaign_id'] === $campaign
                    && $r['identity'] === $c['identity'] && (int) $r['ignored'] === 0));
                usort($refs, static fn($a, $b) => $a['position'] <=> $b['position']);
                if (!$refs) $refs = [null];
                foreach ($refs as $r) $rows[] = [
                    'identity' => $c['identity'], 'latest_at' => $l['observed_at'],
                    'latest_digest' => $l['digest'], 'latest_payload' => $l['payload'],
                    'campaign_schema' => $c['campaign_schema'],
                    'campaign_media_schema' => $c['media_schema'], 'state' => $c['state'],
                    'truncated' => (string) $c['truncated'], 'truncation_reason' => $c['truncation_reason'],
                    'detail_at' => $c['detail_at'], 'campaign_supplier' => $c['supplier_store_id'],
                    'campaign_ignored' => (string) $c['ignored'], 'campaign_refs' => (string) $c['refs_count'],
                    'campaign_bytes' => (string) $c['bytes'],
                    'media_schema' => $r['media_schema'] ?? null, 'position' => $r === null ? null : (string) $r['position'],
                    'url' => $r['url'] ?? null, 'url_sha256' => $r['url_sha256'] ?? null, 'host' => $r['host'] ?? null,
                    'source' => $r['source'] ?? null, 'role' => $r['role'] ?? null,
                    'reference_supplier' => $r['supplier_store_id'] ?? null,
                    'reference_ignored' => $r === null ? null : (string) $r['ignored'],
                ];
            }
            return $rows;
        }
        if (str_contains($q, 'SELECT position,url,url_sha256,host,source,role,supplier_store_id')) {
            $campaign = $this->campaignArg($q); $identity = $this->identityArg($q);
            $rows = array_values(array_filter($this->references, static fn($r) => $r['campaign_id'] === $campaign && $r['identity'] === $identity));
            usort($rows, static fn($a, $b) => $a['position'] <=> $b['position']);
            return array_map(static fn($r) => ['position' => (string) $r['position'], 'url' => $r['url'],
                'url_sha256' => $r['url_sha256'], 'host' => $r['host'], 'source' => $r['source'],
                'role' => $r['role'], 'supplier_store_id' => $r['supplier_store_id']], $rows);
        }
        return [];
    }
    public function query($sql)
    {
        $this->last_error = ''; $q = trim((string) $sql);
        if ($q === 'START TRANSACTION') { $this->snapshot = [$this->references, $this->campaigns]; return 0; }
        if ($q === 'COMMIT') { $this->snapshot = null; return 0; }
        if ($q === 'ROLLBACK') {
            if ($this->snapshot !== null) [$this->references, $this->campaigns] = $this->snapshot;
            $this->snapshot = null; return 0;
        }
        if (str_contains($q, 'CREATE TABLE')) {
            if (preg_match('/`(wp_bakata_visible_catalog_media(?:_campaign)?)`/', $q, $m) === 1) $this->tables[$m[1]] = true;
            return 1;
        }
        if (preg_match('/UPDATE `([^`]+)` SET ignored=1(?:,updated_at=\'([^\']+)\')? WHERE campaign_id=\'([a-f0-9]{64})\'/', $q, $m) === 1) {
            $target = $m[1]; $at = $m[2] ?? null; $campaign = $m[3];
            if (str_ends_with($target, '_campaign')) {
                foreach ($this->campaigns as &$row) if ($row['campaign_id'] === $campaign) { $row['ignored'] = 1; if ($at !== null) $row['updated_at'] = $at; }
                unset($row);
            } else {
                foreach ($this->references as &$row) if ($row['campaign_id'] === $campaign) $row['ignored'] = 1;
                unset($row);
            }
            return 1;
        }
        return 0;
    }
    public function insert($table, $data, $format = null)
    {
        $this->last_error = '';
        if (str_ends_with($table, '_campaign')) {
            foreach ($this->campaigns as $row) if ($row['campaign_id'] === $data['campaign_id'] && $row['identity'] === $data['identity']) {
                $this->last_error = 'Duplicate entry'; return false;
            }
            $this->campaigns[] = $data; return 1;
        }
        foreach ($this->references as $row) {
            if ($row['campaign_id'] === $data['campaign_id'] && $row['identity'] === $data['identity']
                && ($row['position'] === $data['position'] || $row['url_sha256'] === $data['url_sha256'])) {
                $this->last_error = 'Duplicate entry'; return false;
            }
        }
        $this->references[] = $data;
        if ($this->onInsert !== null) {
            $hook = $this->onInsert; $this->onInsert = null; $hook();
        }
        return 1;
    }
    public function update($table, $data, $where, $format = null, $whereFormat = null)
    {
        $this->last_error = '';
        if (str_ends_with($table, '_campaign')) {
            foreach ($this->campaigns as &$row) {
                if ($row['campaign_id'] === $where['campaign_id'] && $row['identity'] === $where['identity']) {
                    $row = array_merge($row, $data);
                    return 1;
                }
            }
            unset($row);
        }
        return 0;
    }
}

/* Canonical run location is scripts/ inside the worktree. The delivered
 * archival copy can point at a checkout with BAKATA_FUNNEL_MEDIA_ROOT. */
$bkRoot = (string) (getenv('BAKATA_FUNNEL_MEDIA_ROOT') ?: '');
if ($bkRoot === '' || !is_file($bkRoot . '/wp-content/plugins/bakata-core/src/Intelligence/FunnelPanel.php')) {
    $bkRoot = dirname(__DIR__);
}
require $bkRoot . '/wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogPanel.php';
require $bkRoot . '/wp-content/plugins/bakata-core/src/Intelligence/AdminCharts.php';
require $bkRoot . '/wp-content/plugins/bakata-core/src/Intelligence/ObservedMarketEvidence.php';
require $bkRoot . '/wp-content/plugins/bakata-core/src/Intelligence/CommercialStage2Store.php';
require $bkRoot . '/wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogMedia.php';
require $bkRoot . '/wp-content/plugins/bakata-core/src/Intelligence/FunnelPanel.php';

use Bakata\Core\Intelligence\FunnelPanel;
use Bakata\Core\Intelligence\VisibleCatalogMedia as Media;

function priv(string $method): ReflectionMethod
{
    $reflection = new ReflectionMethod(FunnelPanel::class, $method);
    $reflection->setAccessible(true);
    return $reflection;
}
function productImages(array $identities): array
{
    return priv('productImages')->invoke(null, $identities);
}
function renderIdentity(array $images, string $identity, string $name, string $size = 'list'): string
{
    return priv('productIdentity')->invoke(null, [
        'name' => $name, 'seed' => $identity, 'images' => $images,
        'media_size' => $size, 'chips' => [], 'metrics' => [],
    ]);
}
function resetMeasuredState(FunnelMediaFakeWpdb $db): void
{
    $db->resetCounters();
    $GLOBALS['bk_filters'] = [];
    $GLOBALS['bk_filter_apply_calls'] = 0;
    $GLOBALS['bk_last_filter_identities'] = null;
    $GLOBALS['bk_last_raw_result'] = null;
    $GLOBALS['bk_attachment_url_calls'] = [];
}
function localUrl(int $id): string
{
    return 'https://example.test/wp-content/uploads/fixture-' . $id . '.jpg';
}

$now = time();
$sourceAt = gmdate('Y-m-d\TH:i:s', $now - 300) . '.000Z';
$detailAt = gmdate('Y-m-d\TH:i:s', $now - 120) . '.000Z';
$createdAt = gmdate('Y-m-d\TH:i:s', $now) . '.000Z';

function freshDb(bool $enabled = true): FunnelMediaFakeWpdb
{
    $db = new FunnelMediaFakeWpdb();
    $db->tables = ['wp_bakata_visible_catalog' => true, 'wp_bakata_visible_catalog_media' => true,
        'wp_bakata_visible_catalog_media_campaign' => true];
    $GLOBALS['wpdb'] = $db;
    $GLOBALS['bk_options'] = [Media::ENABLED_OPTION => $enabled];
    $GLOBALS['bk_known_attachment_ids'] = [];
    return $db;
}
function observationPayload(string $external, string $supplier = '1'): array
{
    return ['external_id' => $external, 'sku' => 'S-' . $external, 'title' => 'Fixture ' . $external,
        'display_price' => 1000, 'suggested_price' => 2000, 'display_stock' => 5,
        'category' => 'Cocina', 'warehouse' => 'Norte', 'store' => 'bakata.store',
        'supplier_store_id' => $supplier];
}
function seedLatest(FunnelMediaFakeWpdb $db, array $payload, string $at): array
{
    $json = json_encode($payload, JSON_THROW_ON_ERROR | JSON_UNESCAPED_UNICODE);
    $identity = hash('sha256', json_encode([$payload['store'], $payload['external_id']], JSON_THROW_ON_ERROR));
    $db->observations[] = ['identity' => $identity, 'observed_at' => $at, 'payload' => $json,
        'digest' => hash('sha256', $json), 'operator_id' => 1];
    return [$identity, $json];
}
function seedAttachment(FunnelMediaFakeWpdb $db, int $id, string $url, string $mime = 'image/jpeg'): void
{
    $db->postRows[$id] = ['ID' => $id, 'post_type' => 'attachment', 'post_status' => 'inherit', 'post_mime_type' => $mime];
    $db->postmetaRows[] = ['post_id' => $id, 'meta_key' => '_bakata_dropi_photo_key',
        'meta_value' => hash('sha256', $url)];
    $GLOBALS['bk_known_attachment_ids'][$id] = true;
}
function fixtureMedia(string $external, string $supplier = '1', int $cdn = 2, int $api = 0,
    array $campaignOverrides = []): array
{
    global $sourceAt, $detailAt, $createdAt;
    $identity = hash('sha256', json_encode(['bakata.store', $external], JSON_THROW_ON_ERROR));
    $campaignId = Media::campaignId('APROB-SINTETICA-0001', 'initial', $supplier);
    $urls = [];
    for ($i = 0; $i < $cdn; $i++) $urls[] = 'https://d39ru7awumhhs2.cloudfront.net/products/' . $external . '/img-' . $i . '.jpg';
    for ($i = 0; $i < $api; $i++) $urls[] = 'https://api.dropi.co/storage/' . $external . '/img-' . $i . '.jpg';
    $refs = []; $primary = false;
    foreach ($urls as $i => $url) {
        $host = str_contains($url, 'cloudfront') ? 'dropi-cdn' : 'dropi-api';
        $role = !$primary && $host === 'dropi-cdn' ? 'primary' : 'additional';
        if ($role === 'primary') $primary = true;
        $refs[] = ['media_schema' => Media::REFERENCE_SCHEMA, 'campaign_id' => $campaignId,
            'identity' => $identity, 'position' => $i, 'url' => $url, 'url_sha256' => hash('sha256', $url),
            'host' => $host, 'source' => $i % 2 ? 'photos' : 'gallery', 'role' => $role,
            'supplier_store_id' => $supplier, 'observed_at' => $detailAt, 'created_at' => $createdAt, 'ignored' => 0];
    }
    $campaign = array_merge(['campaign_schema' => Media::CAMPAIGN_SCHEMA, 'media_schema' => Media::REFERENCE_SCHEMA,
        'campaign_id' => $campaignId, 'identity' => $identity, 'external_id' => $external, 'plane' => 'v2',
        'supplier_store_id' => $supplier, 'state' => 'disponible',
        'request_digest' => Media::requestDigest($campaignId, $identity, $external),
        'detail_digest' => str_repeat('0', 64), 'detail_at' => $detailAt, 'source_observed_at' => $sourceAt,
        'attempts' => 0, 'next_attempt_at' => null, 'parked' => 0, 'last_error_code' => null,
        'refs_count' => count($refs), 'bytes' => array_sum(array_map(static fn($r) => strlen($r['url']), $refs)),
        'truncated' => 0, 'truncation_reason' => null, 'ignored' => 0, 'updated_at' => $createdAt], $campaignOverrides);
    $campaign['detail_digest'] = Media::detailDigest($campaign, $refs);
    return [$campaign, $refs];
}
function seedIdentityWithMedia(FunnelMediaFakeWpdb $db, string $external, int $cdn = 2): array
{
    global $sourceAt;
    [$identity] = seedLatest($db, observationPayload($external), $sourceAt);
    [$campaign, $refs] = fixtureMedia($external, '1', $cdn);
    Media::persist($campaign, $refs);
    return [$identity, $campaign, $refs];
}

try {
    /* Case 1: disabled media registers nothing and queries nothing. */
    $db = freshDb(true);
    [$idDisabled, $campaignDisabled, $refsDisabled] = seedIdentityWithMedia($db, '910001');
    $GLOBALS['bk_options'][Media::ACTIVE_CAMPAIGN_OPTION] = $campaignDisabled['campaign_id'];
    seedAttachment($db, 501, $refsDisabled[0]['url']);
    $GLOBALS['bk_options'][Media::ENABLED_OPTION] = false;
    resetMeasuredState($db);
    Media::register();
    check(($GLOBALS['bk_filters'][Media::FUNNEL_FILTER] ?? []) === [], 'case1: no filter registered while disabled');
    $images = productImages([$idDisabled]);
    check($GLOBALS['bk_filter_apply_calls'] === 1, 'case1: FunnelPanel still applies the filter once');
    check($GLOBALS['bk_last_filter_identities'] === [$idDisabled], 'case1: filter receives the canonical identity');
    check($GLOBALS['bk_last_raw_result'] === [], 'case1: raw filter result is the untouched empty input');
    check($images[$idDisabled] === ['status' => 'pending', 'main' => null, 'gallery' => [], 'alt' => ''],
        'case1: disabled media yields pending');
    check($db->joinQueries === 0 && $db->attachmentQueries === 0 && $db->showTablesQueries === 0,
        'case1: zero media/attachment/table queries while disabled (exact 0/0/0)');
    check($GLOBALS['bk_attachment_url_calls'] === [], 'case1: no attachment URL resolution while disabled');
    $html = renderIdentity($images, $idDisabled, 'Producto deshabilitado');
    check(str_contains($html, 'Imagen pendiente') && str_contains($html, 'Producto deshabilitado'),
        'case1: pending render keeps the listing and the name');
    check(!str_contains($html, '<img'), 'case1: pending render has no img tag');
    section('Case 1 disabled media PASS');

    /* Case 2 + 4 + 5: enabled, local attachments; raw main is the attachment
     * ID, FunnelPanel normalizes IDs to same-site URLs, render is local. */
    $db = freshDb(true);
    [$idA, $campaignA, $refsA] = seedIdentityWithMedia($db, '910001', 4);
    $GLOBALS['bk_options'][Media::ACTIVE_CAMPAIGN_OPTION] = $campaignA['campaign_id'];
    seedAttachment($db, 601, $refsA[0]['url']);
    seedAttachment($db, 602, $refsA[1]['url']);
    seedAttachment($db, 603, $refsA[2]['url']);
    seedAttachment($db, 602, $refsA[3]['url']); // second ref resolves to an existing gallery ID: dedupe
    resetMeasuredState($db);
    Media::register();
    $registered = $GLOBALS['bk_filters'][Media::FUNNEL_FILTER] ?? [];
    check(count($registered) === 1, 'case2: exactly one callback registered when enabled');
    check($registered[0]['callback'] === [Media::class, 'funnelFilter']
        && $registered[0]['priority'] === 10 && $registered[0]['accepted_args'] === 2,
        'case2: registered callback is the real VisibleCatalogMedia::funnelFilter');
    $images = productImages([$idA, $idA, 'no-hex']);
    check($GLOBALS['bk_filter_apply_calls'] === 1, 'case2: one apply_filters dispatch for the batch');
    check($GLOBALS['bk_last_filter_identities'] === [$idA], 'case2: duplicate/invalid identities collapse before dispatch');
    $raw = $GLOBALS['bk_last_raw_result'];
    check($raw[$idA] === ['status' => 'available', 'main' => '601', 'gallery' => ['602', '603'], 'alt' => ''],
        'case2: provider raw main is attachment ID 601, gallery ordered [602,603] and deduplicated');
    check(!str_contains((string) json_encode($raw), 'cloudfront.net')
        && !str_contains((string) json_encode($raw), 'api.dropi.co')
        && !str_contains((string) $raw[$idA]['main'], '://'),
        'case5: provider raw result never carries the remote CDN/API URL');
    check($images[$idA]['status'] === 'available' && $images[$idA]['main'] === localUrl(601)
        && $images[$idA]['gallery'] === [localUrl(602), localUrl(603)] && $images[$idA]['alt'] === '',
        'case2: FunnelPanel normalizes IDs to same-site URLs in order, deduplicated');
    check($GLOBALS['bk_attachment_url_calls'] === [[601, 'medium'], [602, 'medium'], [603, 'medium']],
        'case2: attachment URL stub called once per distinct resolved ref, in order');
    check($db->joinQueries === 1 && $db->attachmentQueries === 1 && $db->showTablesQueries === 3,
        'case2: exact measured queries 1 media join + 1 attachment + 3 table-exists checks');
    $html = renderIdentity($images, $idA, 'Producto fixture', 'detail');
    check(substr_count($html, '<img') === 4, 'case4: detail render has main + zoom + 2 thumbnails');
    check(substr_count($html, 'loading="lazy"') === 3 && substr_count($html, 'decoding="async"') === 4
        && substr_count($html, 'loading="eager"') === 1,
        'case4: zoom/thumbnails are lazy+async, main is eager+async (implemented markup)');
    check(str_contains($html, 'bk-product-zoom') && str_contains($html, 'Ampliar imagen')
        && str_contains($html, 'bk-product-gallery') && str_contains($html, 'aria-label="Imágenes adicionales"'),
        'case4: enlarged view and gallery containers present');
    check(substr_count($html, 'alt="Producto fixture"') === 4, 'case4: every img carries the product alt');
    preg_match_all('/<img[^>]+src="([^"]*)"/', $html, $srcMatches);
    check($srcMatches[1] === [localUrl(601), localUrl(601), localUrl(602), localUrl(603)],
        'case4/5: rendered srcs are exactly the local fixture URLs, main repeated only in the zoom');
    check(!str_contains($html, 'cloudfront.net') && !str_contains($html, 'api.dropi.co'),
        'case5: rendered available markup never contains the remote CDN/API host');
    $htmlList = renderIdentity($images, $idA, 'Producto fixture', 'list');
    check(substr_count($htmlList, '<img') === 4 && str_contains($htmlList, 'width="64"')
        && str_contains($htmlList, 'width="480"'),
        'case4: list render keeps main (64) and enlarged (480) sizes');
    section('Case 2/4/5 available + render PASS');

    /* Case 3a: campaign exists but no local attachment -> pending. */
    $db = freshDb(true);
    [$idNoAttach, $campaignNoAttach] = seedIdentityWithMedia($db, '910002');
    $GLOBALS['bk_options'][Media::ACTIVE_CAMPAIGN_OPTION] = $campaignNoAttach['campaign_id'];
    resetMeasuredState($db);
    Media::register();
    $images = productImages([$idNoAttach]);
    check($GLOBALS['bk_last_raw_result'][$idNoAttach]
        === ['status' => 'pending', 'main' => null, 'gallery' => [], 'alt' => ''],
        'case3a: provider stays pending without a local attachment');
    check($images[$idNoAttach] === ['status' => 'pending', 'main' => null, 'gallery' => [], 'alt' => ''],
        'case3a: FunnelPanel stays pending without a local attachment');
    check($db->joinQueries === 1 && $db->attachmentQueries === 1 && $db->showTablesQueries === 3,
        'case3a: exact queries 1 media + 1 attachment (lookup found nothing)');
    check($GLOBALS['bk_attachment_url_calls'] === [], 'case3a: no attachment URL resolution for pending');
    $html = renderIdentity($images, $idNoAttach, 'Producto sin adjunto');
    check(str_contains($html, 'Imagen pendiente') && str_contains($html, 'bk-product-media')
        && !str_contains($html, '<img') && str_contains($html, 'Producto sin adjunto'),
        'case3a/4: pending render shows monogram + pending indicator, no img, listing intact');

    /* Case 3b: identity with no campaign row at all -> pending, no lookup. */
    $db = freshDb(true);
    [$idNoCampaign] = seedLatest($db, observationPayload('910003'), $sourceAt);
    $GLOBALS['bk_options'][Media::ACTIVE_CAMPAIGN_OPTION] = Media::campaignId('APROB-SINTETICA-0001', 'initial', '1');
    seedAttachment($db, 613, 'https://d39ru7awumhhs2.cloudfront.net/products/910003/img-0.jpg');
    resetMeasuredState($db);
    Media::register();
    $images = productImages([$idNoCampaign]);
    check($images[$idNoCampaign] === ['status' => 'pending', 'main' => null, 'gallery' => [], 'alt' => ''],
        'case3b: identity without a campaign row stays pending (orphan attachment ignored)');
    check($db->joinQueries === 1 && $db->attachmentQueries === 0 && $db->showTablesQueries === 3,
        'case3b: exact queries 1 media + 0 attachments (nothing eligible to resolve)');
    $html = renderIdentity($images, $idNoCampaign, 'Producto sin campaña');
    check(str_contains($html, 'Imagen pendiente') && !str_contains($html, '<img'),
        'case3b/4: pending render without campaign has indicator and no img');
    section('Case 3a/3b pending variants PASS');

    /* Case 3c: campaign/provider incoherent (supplier moved) -> unavailable. */
    $db = freshDb(true);
    [$idMismatch, $campaignMismatch, $refsMismatch] = seedIdentityWithMedia($db, '910004');
    $GLOBALS['bk_options'][Media::ACTIVE_CAMPAIGN_OPTION] = $campaignMismatch['campaign_id'];
    seedAttachment($db, 611, $refsMismatch[0]['url']);
    seedAttachment($db, 612, $refsMismatch[1]['url']);
    foreach ($db->campaigns as &$campaignRow) {
        if ($campaignRow['identity'] === $idMismatch) $campaignRow['supplier_store_id'] = '2';
    }
    unset($campaignRow);
    resetMeasuredState($db);
    Media::register();
    $images = productImages([$idMismatch]);
    check($GLOBALS['bk_last_raw_result'][$idMismatch]
        === ['status' => 'unavailable', 'main' => null, 'gallery' => [], 'alt' => ''],
        'case3c: supplier-mismatched campaign is unavailable at the provider seam');
    check($images[$idMismatch] === ['status' => 'unavailable', 'main' => null, 'gallery' => [], 'alt' => ''],
        'case3c: supplier mismatch stays unavailable through FunnelPanel');
    check($db->joinQueries === 1 && $db->attachmentQueries === 0 && $db->showTablesQueries === 3,
        'case3c: exact queries 1 media + 0 attachments (mismatch hides refs before resolution)');
    $html = renderIdentity($images, $idMismatch, 'Producto incoherente');
    check(str_contains($html, 'Imagen no disponible') && str_contains($html, 'bk-product-media')
        && !str_contains($html, '<img') && str_contains($html, 'Producto incoherente')
        && !str_contains($html, 'cloudfront.net'),
        'case3c/4/5: unavailable render shows its indicator + monogram, no img, no remote URL');

    /* Case 3d: no_disponible campaign -> unavailable (implemented contract). */
    $db = freshDb(true);
    [$idNoDisponible] = seedLatest($db, observationPayload('910005'), $sourceAt);
    [$campaignNoDisponible] = fixtureMedia('910005', '1', 0, 0, ['state' => 'no_disponible', 'bytes' => 0]);
    Media::persist($campaignNoDisponible, []);
    $GLOBALS['bk_options'][Media::ACTIVE_CAMPAIGN_OPTION] = $campaignNoDisponible['campaign_id'];
    resetMeasuredState($db);
    Media::register();
    $images = productImages([$idNoDisponible]);
    check($images[$idNoDisponible] === ['status' => 'unavailable', 'main' => null, 'gallery' => [], 'alt' => ''],
        'case3d: no_disponible campaign is unavailable through FunnelPanel');
    check($db->joinQueries === 1 && $db->attachmentQueries === 0 && $db->showTablesQueries === 3,
        'case3d: exact queries 1 media + 0 attachments');
    $html = renderIdentity($images, $idNoDisponible, 'Producto sin captura útil');
    check(str_contains($html, 'Imagen no disponible') && !str_contains($html, '<img')
        && str_contains($html, 'Producto sin captura útil'),
        'case3d/4: unavailable render keeps the listing intact');
    section('Case 3c/3d unavailable variants PASS');

    /* Case 6 (+5): a page of 6 identities costs exactly one batched media
     * read and one batched attachment lookup, not one query per card. */
    $db = freshDb(true);
    $pageIds = []; $pageCampaign = null; $expectedRawMain = []; $expectedRawGallery = [];
    for ($i = 0; $i < 6; $i++) {
        $external = (string) (920000 + $i);
        [$pageIdentity, $pageCampaignRow, $pageRefs] = seedIdentityWithMedia($db, $external, 2);
        $pageCampaign = $pageCampaignRow;
        $mainId = 800 + $i * 10; $galleryId = 801 + $i * 10;
        seedAttachment($db, $mainId, $pageRefs[0]['url']);
        seedAttachment($db, $galleryId, $pageRefs[1]['url']);
        $pageIds[] = $pageIdentity;
        $expectedRawMain[$pageIdentity] = (string) $mainId;
        $expectedRawGallery[$pageIdentity] = [(string) $galleryId];
    }
    $GLOBALS['bk_options'][Media::ACTIVE_CAMPAIGN_OPTION] = $pageCampaign['campaign_id'];
    resetMeasuredState($db);
    Media::register();
    $images = productImages(array_merge($pageIds, [$pageIds[0], 'invalid']));
    check($GLOBALS['bk_filter_apply_calls'] === 1, 'case6: exactly one filter dispatch for the whole page');
    check($GLOBALS['bk_last_filter_identities'] === $pageIds, 'case6: dispatch carries the 6 unique canonical identities');
    check($db->joinQueries === 1 && $db->attachmentQueries === 1 && $db->showTablesQueries === 3,
        'case6: exact queries for N=6 page: 1 media join + 1 attachment lookup + 3 table-exists');
    check(count($images) === 6, 'case6: six identities mapped');
    $raw = $GLOBALS['bk_last_raw_result'];
    $allAvailable = true; $rawExact = true; $normalizedExact = true;
    foreach ($pageIds as $pageIdentity) {
        $allAvailable = $allAvailable && ($images[$pageIdentity]['status'] ?? null) === 'available';
        $rawExact = $rawExact && ($raw[$pageIdentity]['main'] ?? null) === $expectedRawMain[$pageIdentity]
            && ($raw[$pageIdentity]['gallery'] ?? null) === $expectedRawGallery[$pageIdentity];
        $mainId = (int) $expectedRawMain[$pageIdentity]; $galleryId = (int) $expectedRawGallery[$pageIdentity][0];
        $normalizedExact = $normalizedExact && $images[$pageIdentity]['main'] === localUrl($mainId)
            && $images[$pageIdentity]['gallery'] === [localUrl($galleryId)];
    }
    check($allAvailable, 'case6: all 6 page identities are available');
    check($rawExact, 'case6: raw provider mains/galleries are the attachment IDs in order');
    check($normalizedExact, 'case6: normalized mains/galleries are the same-site URLs in order');
    check(array_column($GLOBALS['bk_attachment_url_calls'], 0)
        === [800, 801, 810, 811, 820, 821, 830, 831, 840, 841, 850, 851],
        'case6: attachment URL stub resolved 12 refs (2 per card) without any $wpdb query');
    check(!str_contains((string) json_encode($raw), 'cloudfront.net')
        && !str_contains((string) json_encode($images), 'cloudfront.net')
        && !str_contains((string) json_encode([$raw, $images]), 'api.dropi.co'),
        'case5: neither raw nor normalized page results contain a remote host');
    $pageHtml = '';
    foreach ($pageIds as $index => $pageIdentity) {
        $pageHtml .= renderIdentity($images, $pageIdentity, 'Producto página ' . $index);
    }
    check(substr_count($pageHtml, '<img') === 18, 'case6/4: six list cards render 3 imgs each (main+zoom+thumb)');
    check(substr_count($pageHtml, 'loading="lazy"') === 12 && substr_count($pageHtml, 'decoding="async"') === 18,
        'case6/4: page renders 12 lazy imgs (zoom+thumb per card) and 18 async imgs');
    check(!str_contains($pageHtml, 'cloudfront.net') && !str_contains($pageHtml, 'api.dropi.co'),
        'case5: page render never contains the remote CDN/API host');
    section('Case 6 page batching (N=6) PASS');

    /* Case 7: two attachments for the same hash -> pending, audited. */
    $db = freshDb(true);
    [$idAmbiguous, $campaignAmbiguous, $refsAmbiguous] = seedIdentityWithMedia($db, '910006');
    $GLOBALS['bk_options'][Media::ACTIVE_CAMPAIGN_OPTION] = $campaignAmbiguous['campaign_id'];
    seedAttachment($db, 701, $refsAmbiguous[0]['url']);
    seedAttachment($db, 702, $refsAmbiguous[0]['url']);
    resetMeasuredState($db);
    Media::register();
    $images = productImages([$idAmbiguous]);
    check($images[$idAmbiguous] === ['status' => 'pending', 'main' => null, 'gallery' => [], 'alt' => ''],
        'case7: ambiguous hash stays pending, no attachment is chosen');
    check($GLOBALS['bk_last_raw_result'][$idAmbiguous]
        === ['status' => 'pending', 'main' => null, 'gallery' => [], 'alt' => ''],
        'case7: provider raw result is pending for the ambiguous hash');
    check(Media::localAudit() === ['urls' => 2, 'hashes' => 2, 'queries' => 1, 'matched' => 0,
            'ambiguous' => 1, 'rejected_urls' => 0, 'rejected_rows' => 0, 'error' => false],
        'case7: localAudit records exactly one ambiguous hash, one query, no match');
    check($db->joinQueries === 1 && $db->attachmentQueries === 1 && $db->showTablesQueries === 3,
        'case7: exact queries 1 media + 1 attachment');
    check($GLOBALS['bk_attachment_url_calls'] === [], 'case7: neither ambiguous ID reaches FunnelPanel URL resolution');
    $html = renderIdentity($images, $idAmbiguous, 'Producto ambiguo');
    check(str_contains($html, 'Imagen pendiente') && !str_contains($html, '<img')
        && !str_contains($html, 'fixture-701') && !str_contains($html, 'fixture-702'),
        'case7/4: ambiguous render is pending with no img and neither candidate ID');
    section('Case 7 ambiguous attachment PASS');

    echo 'Funnel media integration PASS (' . $GLOBALS['bk_assertions'] . " assertions, 0 failures)\n";
} catch (\Throwable $e) {
    echo 'Funnel media integration FAIL after ' . $GLOBALS['bk_assertions'] . " assertion(s): "
        . get_class($e) . ': ' . $e->getMessage() . "\n";
    exit(1);
}

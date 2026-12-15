<?php
declare(strict_types=1);
/*
 * READ-ONLY aggregate pack for wp_<prefix>bakata_visible_catalog.
 * No writes (START TRANSACTION READ ONLY + ROLLBACK), no provider/Dropi calls,
 * no per-product output: payloads are never printed; only aggregate JSON is.
 * Percentiles: nearest-rank over the stated denominator (see pcts()).
 * Run as www-data (uid 33 in the WordPress image) inside the WP container,
 * mirroring infra/research-worker/catalog-census-publication.php bootstrap:
 *   docker cp bk_catalog_stats.php <WP_CONTAINER>:/tmp/bk_catalog_stats.php
 *   docker exec --user 33:33 <WP_CONTAINER> php -d display_errors=0 /tmp/bk_catalog_stats.php > bk_catalog_stats.json
 * WP-CLI variant (only if wp-cli is installed): delete the bootstrap block
 * below and run: wp --path=/var/www/html eval-file /tmp/bk_catalog_stats.php --user=1
 */
// __PURE_START__
function bk_pcts(array $vals): ?array {
    if (!$vals) return null;
    sort($vals, SORT_NUMERIC);
    $n = count($vals);
    $pick = static function (int $p) use ($vals, $n) {
        return $vals[max(0, (int)ceil($p / 100 * $n) - 1)];
    };
    return ['n' => $n, 'min' => $vals[0], 'p5' => $pick(5), 'p25' => $pick(25),
        'median_p50' => $pick(50), 'p75' => $pick(75), 'p95' => $pick(95), 'max' => $vals[$n - 1]];
}
function bk_share_le(array $vals, int $x): ?float {
    if (!$vals) return null;
    $c = 0; foreach ($vals as $v) if ($v <= $x) ++$c;
    return round(100 * $c / count($vals), 2);
}
function bk_share_ge(array $vals, int $x): ?float {
    if (!$vals) return null;
    $c = 0; foreach ($vals as $v) if ($v >= $x) ++$c;
    return round(100 * $c / count($vals), 2);
}
function bk_age_buckets(array $agesHours, int $future, int $invalid): array {
    $b = ['future_gt_now' => $future, 'invalid_observed_at' => $invalid,
        'le_1h' => 0, '1h_to_6h' => 0, '6h_to_24h' => 0, '24h_to_72h' => 0,
        '72h_to_7d' => 0, '7d_to_30d' => 0, 'gt_30d' => 0];
    foreach ($agesHours as $h) {
        if ($h <= 1) ++$b['le_1h'];
        elseif ($h <= 6) ++$b['1h_to_6h'];
        elseif ($h <= 24) ++$b['6h_to_24h'];
        elseif ($h <= 72) ++$b['24h_to_72h'];
        elseif ($h <= 168) ++$b['72h_to_7d'];
        elseif ($h <= 720) ++$b['7d_to_30d'];
        else ++$b['gt_30d'];
    }
    return $b;
}
// __PURE_END__

define('WP_USE_THEMES', false);
define('DOING_CRON', true);
$_SERVER['HTTP_HOST'] = 'bakata.store';
$_SERVER['HTTPS'] = 'on';
$_SERVER['REQUEST_METHOD'] = 'GET';
require '/var/www/html/wp-load.php';
wp_set_current_user(1);
if (!current_user_can('manage_options')) { fwrite(STDERR, "capability denied\n"); exit(2); }

global $wpdb;
$table = $wpdb->prefix . 'bakata_visible_catalog';
if (!preg_match('/\A[A-Za-z0-9_]{1,64}\z/D', $table)) { fwrite(STDERR, "bad table name\n"); exit(2); }
$prior = $wpdb->suppress_errors(true);
$exists = ($wpdb->get_var($wpdb->prepare('SHOW TABLES LIKE %s', $wpdb->esc_like($table))) === $table);
if ($wpdb->last_error !== '') { fwrite(STDERR, "table check failed\n"); exit(3); }
if (!$exists) {
    echo json_encode(['table' => $table, 'table_exists' => false], JSON_PRETTY_PRINT) . "\n";
    $wpdb->suppress_errors($prior);
    exit(0);
}
$now = time();
if ($wpdb->query('START TRANSACTION READ ONLY') === false) { fwrite(STDERR, "read-only tx unavailable\n"); exit(3); }

$check = static function () use ($wpdb): void {
    if ($wpdb->last_error !== '') throw new RuntimeException('read failed');
};
$one = static function (string $sql) use ($wpdb, $check): array {
    $r = $wpdb->get_row($sql, ARRAY_A); $check();
    if (!is_array($r)) throw new RuntimeException('read failed');
    return $r;
};
$many = static function (string $sql) use ($wpdb, $check): array {
    $r = $wpdb->get_results($sql, ARRAY_A); $check();
    if (!is_array($r)) throw new RuntimeException('read failed');
    return $r;
};
$ints = static function (array $r, array $keys): array {
    $o = []; foreach ($keys as $k) $o[$k] = (int)($r[$k] ?? 0); return $o;
};

$latestCte = "WITH latest AS (
    SELECT t.identity,t.observed_at,t.digest,t.payload FROM `$table` t
    JOIN (SELECT identity,MAX(observed_at) latest_at FROM `$table` GROUP BY identity) l
    ON l.identity=t.identity AND l.latest_at=t.observed_at
), vals AS (
    SELECT identity,observed_at,digest,payload,
      CASE WHEN JSON_TYPE(JSON_EXTRACT(payload,'$.display_price'))='INTEGER' THEN CAST(JSON_VALUE(payload,'$.display_price') AS SIGNED) END AS price,
      CASE WHEN JSON_TYPE(JSON_EXTRACT(payload,'$.suggested_price'))='INTEGER' THEN CAST(JSON_VALUE(payload,'$.suggested_price') AS SIGNED) END AS suggested,
      CASE WHEN JSON_TYPE(JSON_EXTRACT(payload,'$.display_stock'))='INTEGER' THEN CAST(JSON_VALUE(payload,'$.display_stock') AS SIGNED) END AS stock,
      JSON_VALUE(payload,'$.sku') AS sku,
      JSON_VALUE(payload,'$.title') AS title,
      JSON_VALUE(payload,'$.category') AS category,
      JSON_VALUE(payload,'$.warehouse') AS warehouse,
      JSON_VALUE(payload,'$.store') AS store,
      JSON_VALUE(payload,'$.supplier_store_id') AS supplier_store_id,
      JSON_TYPE(JSON_EXTRACT(payload,'$.supplier_store_id')) AS supplier_id_type,
      OCTET_LENGTH(payload) AS payload_bytes
    FROM latest
)";

$staleLo = gmdate('Y-m-d\TH:i:s', $now - 86400) . '.000Z';
$futureHi = gmdate('Y-m-d\TH:i:s', $now) . '.999Z';

try {
    $tot = $one("SET STATEMENT max_statement_time=5 FOR SELECT COUNT(*) AS observations,COUNT(DISTINCT identity) AS identities,MIN(observed_at) AS oldest_all,MAX(observed_at) AS newest_all FROM `$table`");
    $agg = $one("SET STATEMENT max_statement_time=5 FOR $latestCte SELECT COUNT(*) AS n,
        SUM(price IS NULL) AS price_null,SUM(price=0) AS price_zero,SUM(price<0) AS price_negative,
        SUM(price>10000000000) AS price_over_decode_cap,
        SUM(suggested IS NULL) AS suggested_null,SUM(suggested=0) AS suggested_zero,SUM(suggested<0) AS suggested_negative,
        SUM(suggested>10000000000) AS suggested_over_decode_cap,
        SUM(stock IS NULL) AS stock_null,SUM(stock=0) AS stock_zero,SUM(stock<0) AS stock_negative,
        SUM(stock>10000000) AS stock_over_decode_cap,
        SUM(price IS NOT NULL AND suggested IS NOT NULL AND suggested-price<0) AS spread_negative,
        SUM(price IS NOT NULL AND suggested IS NOT NULL AND suggested-price=0) AS spread_zero,
        SUM(sku IS NULL OR TRIM(sku)='') AS sku_missing,
        SUM(category IS NULL OR TRIM(category)='') AS category_missing,
        SUM(warehouse IS NULL OR TRIM(warehouse)='') AS warehouse_missing,
        SUM(store IS NULL OR TRIM(store)='') AS store_missing,
        SUM(title IS NULL OR TRIM(title)='') AS title_missing,
        SUM(title IS NOT NULL AND CHAR_LENGTH(TRIM(title))<20) AS title_under_20_chars,
        SUM(payload_bytes>16384) AS payload_over_16384,
        SUM(supplier_id_type='STRING') AS v2_rows,
        SUM(supplier_id_type IS NULL) AS v1_rows_no_supplier_store_id,
        SUM(supplier_id_type IS NOT NULL AND supplier_id_type<>'STRING') AS supplier_store_id_other_type,
        SUM(observed_at<'$staleLo') AS stale_gt_24h_sql, SUM(observed_at>'$futureHi') AS future_sql,
        COUNT(DISTINCT NULLIF(TRIM(category),'')) AS distinct_category_nonempty,
        COUNT(DISTINCT NULLIF(TRIM(warehouse),'')) AS distinct_warehouse_nonempty,
        COUNT(DISTINCT NULLIF(TRIM(store),'')) AS distinct_store_nonempty,
        COUNT(DISTINCT NULLIF(TRIM(sku),'')) AS distinct_sku_nonempty
        FROM vals");
    $latestN = (int)$agg['n'];
    if ($latestN > 120000) throw new RuntimeException('latest scope exceeds pack bound');

    $numRows = $many("SET STATEMENT max_statement_time=5 FOR $latestCte SELECT price,suggested,stock,observed_at FROM vals");
    $prices = []; $pricesPos = []; $sugg = []; $suggPos = []; $stocks = []; $stocksPos = [];
    $spreads = []; $spreadsBothPos = []; $ages = []; $future = 0; $invalidAge = 0;
    foreach ($numRows as $r) {
        $p = $r['price'] === null ? null : (int)$r['price'];
        $s = $r['suggested'] === null ? null : (int)$r['suggested'];
        $st = $r['stock'] === null ? null : (int)$r['stock'];
        if ($p !== null) { $prices[] = $p; if ($p > 0) $pricesPos[] = $p; }
        if ($s !== null) { $sugg[] = $s; if ($s > 0) $suggPos[] = $s; }
        if ($st !== null) { $stocks[] = $st; if ($st > 0) $stocksPos[] = $st; }
        if ($p !== null && $s !== null) {
            $spreads[] = $s - $p;
            if ($p > 0 && $s > 0) $spreadsBothPos[] = $s - $p;
        }
        $ts = is_string($r['observed_at'] ?? null) ? strtotime($r['observed_at']) : false;
        if ($ts === false) ++$invalidAge;
        elseif ($ts > $now) ++$future;
        else $ages[] = round(($now - $ts) / 3600, 4);
    }
    unset($numRows);

    $hist = static function (string $expr, string $where = '') use ($many, $latestCte): array {
        $rows = $many("SET STATEMENT max_statement_time=5 FOR $latestCte SELECT $expr AS label,COUNT(*) AS n FROM vals $where GROUP BY $expr ORDER BY n DESC,label ASC LIMIT 20");
        $out = []; $topSum = 0;
        foreach ($rows as $r) {
            $label = ($r['label'] === null || trim((string)$r['label']) === '') ? '__missing__' : (string)$r['label'];
            $out[] = ['label' => $label, 'n' => (int)$r['n']]; $topSum += (int)$r['n'];
        }
        return ['top20' => $out, 'top20_sum' => $topSum];
    };
    $catH = $hist('category');
    $whH = $hist('warehouse');
    $storeH = $hist('store');
    $supH = $hist('supplier_store_id', "WHERE supplier_id_type='STRING'");

    $dupSku = $one("SET STATEMENT max_statement_time=5 FOR $latestCte SELECT COUNT(*) AS dup_groups,COALESCE(SUM(n),0) AS products_in_dup_groups,COALESCE(MAX(n),0) AS max_group_size FROM (SELECT COUNT(*) AS n FROM vals WHERE sku IS NOT NULL AND TRIM(sku)<>'' GROUP BY store,sku HAVING COUNT(*)>1) d");
    $dupTitle = $one("SET STATEMENT max_statement_time=5 FOR $latestCte SELECT COUNT(*) AS dup_groups,COALESCE(SUM(n),0) AS products_in_dup_groups,COALESCE(MAX(n),0) AS max_group_size FROM (SELECT COUNT(*) AS n FROM vals WHERE title IS NOT NULL AND TRIM(title)<>'' GROUP BY LOWER(TRIM(title)) HAVING COUNT(*)>1) d");
    $perId = $many("SET STATEMENT max_statement_time=5 FOR SELECT cnt,COUNT(*) AS identities FROM (SELECT COUNT(*) AS cnt FROM `$table` GROUP BY identity) s GROUP BY cnt ORDER BY cnt ASC");

    $digest = ['status' => 'skipped_latest_over_10000', 'latest_n' => $latestN];
    if ($latestN <= 10000) {
        $rows = $many("SET STATEMENT max_statement_time=3 FOR WITH latest AS (
            SELECT t.identity,t.observed_at,t.digest,t.payload FROM `$table` t
            JOIN (SELECT identity,MAX(observed_at) latest_at FROM `$table` GROUP BY identity) l
            ON l.identity=t.identity AND l.latest_at=t.observed_at
        ) SELECT digest,payload FROM latest ORDER BY identity");
        $bad = 0;
        foreach ($rows as $r) if (!hash_equals((string)$r['digest'], hash('sha256', (string)$r['payload']))) ++$bad;
        unset($rows);
        $digest = ['status' => 'checked', 'latest_n' => $latestN, 'digest_mismatch' => $bad];
    }

    $out = [
        'table' => $table,
        'table_exists' => true,
        'generated_at_utc' => gmdate('Y-m-d\TH:i:s\Z', $now),
        'basis' => 'latest observation per identity unless key says _all',
        'percentile_method' => 'nearest-rank: sorted ascending, p = value at ceil(p/100*n) (1-based), denominator = stated n',
        'totals_all_observations' => [
            'observations' => (int)$tot['observations'],
            'distinct_identities' => (int)$tot['identities'],
            'oldest_observed_at' => $tot['oldest_all'],
            'newest_observed_at' => $tot['newest_all'],
            'observations_per_identity_histogram' => array_map(
                static fn($r) => ['observations_per_identity' => (int)$r['cnt'], 'identities' => (int)$r['identities']], $perId),
        ],
        'latest_counts' => $ints($agg, ['n','price_null','price_zero','price_negative','price_over_decode_cap',
            'suggested_null','suggested_zero','suggested_negative','suggested_over_decode_cap',
            'stock_null','stock_zero','stock_negative','stock_over_decode_cap',
            'spread_negative','spread_zero','sku_missing','category_missing','warehouse_missing',
            'store_missing','title_missing','title_under_20_chars','payload_over_16384',
            'v2_rows','v1_rows_no_supplier_store_id','supplier_store_id_other_type',
            'stale_gt_24h_sql','future_sql','distinct_category_nonempty','distinct_warehouse_nonempty',
            'distinct_store_nonempty','distinct_sku_nonempty']),
        'price_distributions' => [
            'display_price_nonnull' => bk_pcts($prices),
            'display_price_positive' => bk_pcts($pricesPos),
            'suggested_price_nonnull' => bk_pcts($sugg),
            'suggested_price_positive' => bk_pcts($suggPos),
            'spread_suggested_minus_display_nonnull_pair' => bk_pcts($spreads),
            'spread_both_positive' => bk_pcts($spreadsBothPos),
        ],
        'stock_distribution' => [
            'stock_nonnull' => bk_pcts($stocks),
            'stock_positive' => bk_pcts($stocksPos),
        ],
        'age_hours_latest' => [
            'buckets' => bk_age_buckets($ages, $future, $invalidAge),
            'age_nonnegative_hours' => bk_pcts($ages),
        ],
        'legacy_policy_percentile_ranks' => [
            // Existing VisibleCatalogQuality::POLICY constants, mapped to observed percentiles (not endorsed thresholds).
            'stock_pct_le_20_among_stock_positive' => bk_share_le($stocksPos, 20),
            'stock_pct_lt_20_among_stock_positive' => $stocksPos ? round(100 * count(array_filter($stocksPos, static fn($v) => $v < 20)) / count($stocksPos), 2) : null,
            'suggested_pct_le_60000_among_suggested_positive' => bk_share_le($suggPos, 60000),
            'suggested_pct_le_150000_among_suggested_positive' => bk_share_le($suggPos, 150000),
            'suggested_pct_in_60000_150000_among_suggested_positive' => $suggPos ? round(100 * count(array_filter($suggPos, static fn($v) => $v >= 60000 && $v <= 150000)) / count($suggPos), 2) : null,
            'spread_pct_ge_30000_among_both_positive' => bk_share_ge($spreadsBothPos, 30000),
        ],
        'histograms_top20' => [
            'category_exact_combined_string' => $catH + ['tail_products_beyond_top20_nonmissing_or_total' => $latestN - $catH['top20_sum']],
            'warehouse_label' => $whH + ['tail_products_beyond_top20' => $latestN - $whH['top20_sum']],
            'store' => $storeH + ['tail_products_beyond_top20' => $latestN - $storeH['top20_sum']],
            'supplier_store_id_v2_only' => $supH,
        ],
        'duplicates_latest' => [
            'same_store_plus_sku' => $ints($dupSku, ['dup_groups','products_in_dup_groups','max_group_size']),
            'same_lower_trimmed_title_suspect_only' => $ints($dupTitle, ['dup_groups','products_in_dup_groups','max_group_size']),
        ],
        'digest_check_latest' => $digest,
        'notes' => [
            'display_price_in_server_projection_is_derived_not_raw_sale_price_see_SessionCatalogPilot_displayPrice',
            'stock_null_conflates_variable_type_and_malformed_or_multiwarehouse_see_simpleStock',
            'no_image_description_currency_type_or_warehouse_id_fields_exist_in_payload',
        ],
    ];
    echo json_encode($out, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES) . "\n";
} finally {
    $wpdb->query('ROLLBACK');
    $wpdb->suppress_errors($prior);
}

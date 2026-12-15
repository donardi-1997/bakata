<?php
/**
 * Subscriber for the vendor `wc_dropi_products_request_data` filter.
 *
 * The patched vendor ProductsModel sends $data['category'] as an array of
 * the raw dropdown values, which are numeric category ids, while the
 * provider products index expects category names: every numeric id
 * therefore returns zero rows. This subscriber rewrites a numeric id to
 * its category name (e.g. ["1248"] -> ["Ropa Deportiva"]) and leaves the
 * payload byte-unchanged whenever no mapping is available, so failures
 * stay visible instead of silently dropping the filter.
 *
 * Category list sources, in order, all fail-visible (null = no mapping):
 *  1. Guarded vendor probe: JPIODFW_ProductsModel::getCategories(). The
 *     method name is attested once in repo docs (30 categories returned
 *     through the connector); the receiver follows the existing direct
 *     vendor-class precedent (SessionCatalogPilot). No-arg call only,
 *     Throwable-guarded, any echoed output discarded, result strictly
 *     parsed as id+name entries. Unverified against the live vendor.
 *  2. Remote read: GET https://api.dropi.co/integrations/categories/
 *     (allowlisted for this plugin in CatalogProxy) with the
 *     dropi-integration-key header. The token row is resolved through
 *     the attested JPIODFW_TokenModel::getTokenById(int) accessor; the
 *     token itself is never logged or stored. This read runs inside the
 *     vendor getProducts() call stack, which ProviderHttpAccess requires
 *     for provider HTTP access; a denial yields WP_Error and no mapping.
 *
 * Successful non-empty maps are cached for one hour in a transient so an
 * admin page load does not repeat the provider read. Failures are never
 * cached. No category id => name pair is hardcoded anywhere.
 */
declare(strict_types=1);

namespace Bakata\Core\Commerce;

final class DropifyCategoryNameFilter
{
    public const TRANSIENT = 'bakata_dropi_category_names_v1';
    public const TRANSIENT_TTL = 3600;
    public const CATEGORIES_URL = 'https://api.dropi.co/integrations/categories/';

    private const MAX_RESPONSE_BYTES = 524288;
    private const MAX_CATEGORIES = 1000;
    // Bound for the integration token consumed as a request header,
    // mirroring the CatalogProxy header validation (control characters
    // rejected, value length capped).
    private const MAX_TOKEN_LENGTH = 1024;
    // Token-row id candidate attested by SessionCatalogPilot::STORE, the
    // only bakata-core production use of this vendor class. A missing row
    // or token yields no mapping (fail-visible), never a guessed token.
    // Operators may override with the BAKATA_DROPIFY_CATEGORY_TOKEN_ID
    // constant naming their configured token row.
    private const FALLBACK_TOKEN_ID = 2;

    public static function register(): void
    {
        add_filter('wc_dropi_products_request_data', [self::class, 'filter'], 10, 2);
    }

    /**
     * Producer signature: ($data, $context) where $context carries the raw
     * 'category', 'have_stock' and 'have_description' values. Only $data
     * is rewritten; non-array payloads pass through untouched.
     */
    public static function filter(mixed $data, mixed $context = null): mixed
    {
        if (!is_array($data)) {
            return $data;
        }
        try {
            $mapper = new CategoryNameMapper(static fn () => self::categoryMap());
            return $mapper->apply($data, $context);
        } catch (\Throwable) {
            return $data;
        }
    }

    /**
     * Category id => name map: transient cache first, then the fetcher.
     * Only a successful non-empty map is cached (TTL one hour).
     *
     * @return array<string, string>|null
     */
    public static function categoryMap(?callable $fetcher = null): ?array
    {
        if (function_exists('get_transient')) {
            $cached = CategoryNameMapper::normalizeMap(get_transient(self::TRANSIENT));
            if ($cached !== null) {
                return $cached;
            }
        }
        $fetcher ??= static fn () => self::fetchCategoryMap();
        try {
            $map = CategoryNameMapper::normalizeMap($fetcher());
        } catch (\Throwable) {
            return null;
        }
        if ($map === null) {
            return null;
        }
        if (function_exists('set_transient')) {
            try {
                set_transient(self::TRANSIENT, $map, self::TRANSIENT_TTL);
            } catch (\Throwable) {
                // A cache write failure must not lose the fetched map.
            }
        }
        return $map;
    }

    /**
     * Normalize a decoded categories payload (object/array/JSON string)
     * into an id => name map. Accepts a bare list or the provider
     * envelope's `objects`/`data` list; entries are arrays or objects
     * with an `id` (or `category_id`) and a `name`. Anything else —
     * including an explicit isSuccess=false — yields null. Pure: no
     * WordPress calls, so tests can exercise it directly.
     *
     * @return array<string, string>|null
     */
    public static function normalizeCategoryList(mixed $decoded): ?array
    {
        if (is_string($decoded)) {
            $decoded = json_decode($decoded, true);
        }
        if (is_object($decoded)) {
            $decoded = get_object_vars($decoded);
        }
        if (!is_array($decoded)) {
            return null;
        }
        if (($decoded['isSuccess'] ?? null) === false) {
            return null;
        }
        if (array_is_list($decoded)) {
            $list = $decoded;
        } elseif (isset($decoded['objects']) && is_array($decoded['objects'])) {
            $list = $decoded['objects'];
        } elseif (isset($decoded['data']) && is_array($decoded['data'])) {
            $list = $decoded['data'];
        } else {
            return null;
        }
        if (count($list) > self::MAX_CATEGORIES) {
            return null;
        }
        $map = [];
        foreach ($list as $entry) {
            if (is_object($entry)) {
                $entry = get_object_vars($entry);
            }
            if (!is_array($entry)) {
                continue;
            }
            $id = $entry['id'] ?? $entry['category_id'] ?? null;
            $name = $entry['name'] ?? null;
            if ((!is_int($id) && !is_string($id)) || !is_string($name)) {
                continue;
            }
            $name = trim($name);
            // A digit-only "name" would be sent back as another id.
            if ($name === '' || ctype_digit($name) || isset($map[$id])) {
                continue;
            }
            $map[$id] = $name;
        }
        return CategoryNameMapper::normalizeMap($map);
    }

    /** @return array<string, string>|null */
    private static function fetchCategoryMap(): ?array
    {
        $map = self::vendorCategoryMap();
        return $map ?? self::remoteCategoryMap();
    }

    /**
     * Guarded vendor probe (see class docblock). Any vendor absence,
     * signature mismatch, thrown error or unparsable result yields null
     * and the remote read below takes over.
     *
     * @return array<string, string>|null
     */
    private static function vendorCategoryMap(): ?array
    {
        try {
            if (!class_exists('JPIODFW_ProductsModel')
                || !method_exists('JPIODFW_ProductsModel', 'GetInstance')
                || !method_exists('JPIODFW_ProductsModel', 'getCategories')) {
                return null;
            }
            $model = self::callDiscardingOutput(
                static fn () => \JPIODFW_ProductsModel::GetInstance()
            );
            if (!is_object($model) || !method_exists($model, 'getCategories')) {
                return null;
            }
            $result = self::callDiscardingOutput(
                static fn () => $model->getCategories()
            );
            return self::normalizeCategoryList($result);
        } catch (\Throwable) {
            return null;
        }
    }

    /**
     * Run a vendor instantiation/call with any echoed output discarded.
     * A thrown error (including signature mismatches such as an
     * ArgumentCountError) yields null. Buffers are drained down to the
     * level seen on entry; the loop breaks if the level stops
     * decreasing (e.g. a non-cleanable buffer) instead of spinning.
     */
    private static function callDiscardingOutput(callable $call): mixed
    {
        $level = ob_get_level();
        ob_start();
        try {
            $result = $call();
        } catch (\Throwable) {
            $result = null;
        }
        while (ob_get_level() > $level) {
            $before = ob_get_level();
            if (!ob_end_clean() || ob_get_level() >= $before) {
                break;
            }
        }
        return $result;
    }

    /**
     * Remote read of the allowlisted categories endpoint. Bounded
     * timeout, no redirects, TLS enforced, body size capped. The
     * integration token is sent only as a request header.
     *
     * @return array<string, string>|null
     */
    private static function remoteCategoryMap(): ?array
    {
        try {
            if (!function_exists('wp_remote_get')
                || !function_exists('wp_remote_retrieve_response_code')
                || !function_exists('wp_remote_retrieve_body')
                || !function_exists('is_wp_error')) {
                return null;
            }
            $token = self::storeToken();
            if ($token === null || $token === '') {
                return null;
            }
            $response = wp_remote_get(self::CATEGORIES_URL, [
                'headers' => [
                    'Accept' => 'application/json',
                    'dropi-integration-key' => $token,
                ],
                'timeout' => 10,
                'redirection' => 0,
                'sslverify' => true,
                'reject_unsafe_urls' => true,
            ]);
            if (is_wp_error($response)
                || (int) wp_remote_retrieve_response_code($response) !== 200) {
                return null;
            }
            $body = wp_remote_retrieve_body($response);
            if (!is_string($body) || $body === '' || strlen($body) > self::MAX_RESPONSE_BYTES) {
                return null;
            }
            return self::normalizeCategoryList($body);
        } catch (\Throwable) {
            return null;
        }
    }

    /**
     * Integration token for a configured token row, via the attested
     * JPIODFW_TokenModel::getTokenById(int) accessor (rows expose
     * ->token). Returns null when the vendor model is unavailable or no
     * candidate row carries a token. Never logged.
     */
    private static function storeToken(): ?string
    {
        if (!class_exists('JPIODFW_TokenModel')
            || !method_exists('JPIODFW_TokenModel', 'getTokenById')) {
            return null;
        }
        $candidates = [];
        if (defined('BAKATA_DROPIFY_CATEGORY_TOKEN_ID')) {
            $configured = constant('BAKATA_DROPIFY_CATEGORY_TOKEN_ID');
            if (is_int($configured) || (is_string($configured) && ctype_digit(trim($configured)))) {
                $candidates[] = (int) $configured;
            }
        }
        $candidates[] = self::FALLBACK_TOKEN_ID;
        $model = self::callDiscardingOutput(
            static fn () => new \JPIODFW_TokenModel()
        );
        if (!is_object($model)) {
            return null;
        }
        foreach (array_unique($candidates) as $id) {
            if ($id < 1) {
                continue;
            }
            try {
                $row = self::firstTokenRow($model->getTokenById($id));
            } catch (\Throwable) {
                continue;
            }
            if ($row !== null && isset($row->token) && is_string($row->token)) {
                $token = trim($row->token);
                // Validate at consumption: a token is sent as a request
                // header, so reject control characters (CRLF injection)
                // and over-long values; treat them as missing.
                if ($token !== ''
                    && strlen($token) <= self::MAX_TOKEN_LENGTH
                    && preg_match('/[\x00-\x1f\x7f]/', $token) === 0) {
                    return $token;
                }
            }
        }
        return null;
    }

    /** First token row from an array of rows (or a bare row object). */
    private static function firstTokenRow(mixed $rows): ?object
    {
        if (is_object($rows)) {
            return $rows;
        }
        if (!is_array($rows) || $rows === []) {
            return null;
        }
        $first = reset($rows);
        return is_object($first) ? $first : null;
    }
}

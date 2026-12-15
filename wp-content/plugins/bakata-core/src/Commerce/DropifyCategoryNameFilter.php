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
 * Category list sources, all fail-visible (null = no mapping):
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
 * On each cache miss BOTH sources are collected and unioned, with the
 * remote map winning conflicts, so a shape mismatch in one source does
 * not hide entries the other source can parse. The live shape of
 * neither source is attested in this repo (only the
 * {isSuccess, objects:[...]} envelope style and name-only
 * product-embedded categories are), so the parser tolerates a widened
 * set of id/name key spellings and envelope nestings while keeping
 * every existing bound (size caps, name validation, explicit
 * isSuccess=false rejection, fail-visible null on mismatch).
 *
 * Successful non-empty maps are cached for one hour in a transient so an
 * admin page load does not repeat the provider read. Failures are never
 * cached as maps. No category id => name pair is hardcoded anywhere.
 *
 * On each cache-miss resolution a sanitized diagnostics transient
 * (bakata_dropi_category_diag_v1, one hour) records only the per-source
 * outcome enums, entry counts, structural top-level and first-entry key
 * names (and the probe return type's class name), and a timestamp —
 * never token values, category names/values, bodies, headers or
 * exception text. Its purpose is diagnosing an unverified live shape
 * from key names and outcomes alone, without exposing payload data.
 */
declare(strict_types=1);

namespace Bakata\Core\Commerce;

final class DropifyCategoryNameFilter
{
    public const TRANSIENT = 'bakata_dropi_category_names_v1';
    public const DIAG_TRANSIENT = 'bakata_dropi_category_diag_v1';
    public const TRANSIENT_TTL = 3600;
    public const CATEGORIES_URL = 'https://api.dropi.co/integrations/categories/';

    // Entry key spellings accepted by the parser, in priority order:
    // the first key present in an entry wins. No live shape is attested
    // for either category source (see class docblock), so the tolerated
    // spellings are widened beyond the originally assumed id/name pair.
    private const ENTRY_ID_KEYS = ['id', 'category_id', 'id_category', 'term_id', 'ID', 'cod', 'code'];
    private const ENTRY_NAME_KEYS = ['name', 'label', 'nombre', 'title', 'category_name'];
    private const ENVELOPE_KEYS = ['objects', 'data', 'categories', 'results', 'items'];

    private const MAX_RESPONSE_BYTES = 524288;
    private const MAX_CATEGORIES = 1000;
    // Mirrors CategoryNameMapper::MAX_NAME_LENGTH (which stays private
    // there): names longer than this are rejected by the parser and
    // again by normalizeMap.
    private const MAX_NAME_LENGTH = 200;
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
            $mapper = new CategoryNameMapper(static fn () => self::categoryMapForPayload());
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
     * Category id => name map for payload rewriting outside the vendor
     * filter call site (ProviderHttpAccess HTTP-layer rewrite). Reuses
     * exactly the categoryMap() resolution: transient cache first, then
     * probe+remote union with diagnostics written on a cache miss and
     * only a successful non-empty map cached. Null means no mapping is
     * available and callers must leave the payload untouched.
     *
     * @return array<string, string>|null
     */
    public static function categoryMapForPayload(): ?array
    {
        return self::categoryMap();
    }

    /**
     * Normalize a decoded categories payload (object/array/JSON string)
     * into an id => name map. Tolerates, beyond the originally assumed
     * shape: entry id keys id/category_id/id_category/term_id/ID/cod/
     * code and name keys name/label/nombre/title/category_name (first
     * present key wins for each); envelope keys objects/data/
     * categories/results/items, nested data.objects/.categories/.items
     * envelopes, bare lists, and stdClass envelopes/entries/lists
     * (enumerated via get_object_vars); entry ids as int, digit-string
     * or integral float. All prior bounds are kept: at most
     * MAX_CATEGORIES entries, digit-only/control-character/over-long
     * names rejected, explicit isSuccess=false rejected, and any
     * mismatch yields null (fail-visible). Pure: no WordPress calls, so
     * tests can exercise it directly.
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
        $list = self::extractCategoryList($decoded);
        if ($list === null || count($list) > self::MAX_CATEGORIES) {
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
            $idValue = null;
            $idFound = false;
            foreach (self::ENTRY_ID_KEYS as $idKey) {
                if (array_key_exists($idKey, $entry)) {
                    $idValue = $entry[$idKey];
                    $idFound = true;
                    break;
                }
            }
            $nameValue = null;
            $nameFound = false;
            foreach (self::ENTRY_NAME_KEYS as $nameKey) {
                if (array_key_exists($nameKey, $entry)) {
                    $nameValue = $entry[$nameKey];
                    $nameFound = true;
                    break;
                }
            }
            if (!$idFound || !$nameFound || !is_string($nameValue)) {
                continue;
            }
            $id = self::normalizeEntryId($idValue);
            if ($id === null) {
                continue;
            }
            $name = trim($nameValue);
            // A digit-only "name" would be sent back as another id;
            // control characters and over-long values are rejected
            // here and again by normalizeMap below.
            if ($name === ''
                || ctype_digit($name)
                || preg_match('/[\x00-\x1f\x7f]/', $name) === 1
                || strlen($name) > self::MAX_NAME_LENGTH
                || isset($map[$id])) {
                continue;
            }
            $map[$id] = $name;
        }
        return CategoryNameMapper::normalizeMap($map);
    }

    /**
     * Extract the entry list from a decoded envelope array: a bare
     * list, an int-keyed object enumeration, or the first envelope key
     * (objects/data/categories/results/items) holding a list, descending
     * into nested envelopes such as data.objects. An explicit
     * isSuccess=false at any descended level rejects the whole payload.
     * Returns null when no list is found at any level.
     *
     * @return list<mixed>|null
     */
    private static function extractCategoryList(array $decoded, int $depth = 0): ?array
    {
        if ($depth > 4) {
            return null;
        }
        if (($decoded['isSuccess'] ?? null) === false) {
            return null;
        }
        if (array_is_list($decoded)) {
            return $decoded;
        }
        if (self::isIntKeyedArray($decoded)) {
            return array_values($decoded);
        }
        foreach (self::ENVELOPE_KEYS as $key) {
            if (!array_key_exists($key, $decoded)) {
                continue;
            }
            $candidate = $decoded[$key];
            $list = self::categoryListValue($candidate);
            if ($list !== null) {
                return $list;
            }
            $nested = is_object($candidate) ? get_object_vars($candidate) : $candidate;
            if (is_array($nested)) {
                if (($nested['isSuccess'] ?? null) === false) {
                    return null;
                }
                $list = self::extractCategoryList($nested, $depth + 1);
                if ($list !== null) {
                    return $list;
                }
            }
        }
        // Bare object-as-map of entries (e.g. a stdClass whose properties
        // are the entries, keyed by something other than index): when no
        // envelope key matched but values look like entries, enumerate them.
        if (self::hasEntryLikeValue($decoded)) {
            return array_values($decoded);
        }
        return null;
    }

    /**
     * Entry list held directly by an envelope value: a list array, an
     * int-keyed array, or an object enumerated via get_object_vars
     * (an "objects" value shipped as an object, keyed by index or by
     * any other property name, has its values enumerated). Associative
     * arrays holding entry-like values are enumerated the same way.
     * Values that look like nested envelopes (envelope keys or
     * isSuccess present) yield null here so the caller descends into
     * them instead of mistaking their contents for entries.
     *
     * @return list<mixed>|null
     */
    private static function categoryListValue(mixed $value): ?array
    {
        $wasObject = is_object($value);
        if ($wasObject) {
            $value = get_object_vars($value);
        }
        if (!is_array($value)) {
            return null;
        }
        if (array_is_list($value)) {
            return $value;
        }
        if (self::isIntKeyedArray($value)) {
            return array_values($value);
        }
        if (self::hasEnvelopeKey($value)) {
            return null;
        }
        if ($wasObject || self::hasEntryLikeValue($value)) {
            return array_values($value);
        }
        return null;
    }

    private static function hasEnvelopeKey(array $value): bool
    {
        if (array_key_exists('isSuccess', $value)) {
            return true;
        }
        foreach (self::ENVELOPE_KEYS as $key) {
            if (array_key_exists($key, $value)) {
                return true;
            }
        }
        return false;
    }

    /** True when at least one value looks like a category entry. */
    private static function hasEntryLikeValue(array $value): bool
    {
        foreach ($value as $candidate) {
            if (is_object($candidate)) {
                $candidate = get_object_vars($candidate);
            }
            if (!is_array($candidate)) {
                continue;
            }
            foreach (self::ENTRY_ID_KEYS as $idKey) {
                if (array_key_exists($idKey, $candidate)) {
                    return true;
                }
            }
            foreach (self::ENTRY_NAME_KEYS as $nameKey) {
                if (array_key_exists($nameKey, $candidate)) {
                    return true;
                }
            }
        }
        return false;
    }

    private static function isIntKeyedArray(array $value): bool
    {
        if ($value === []) {
            return false;
        }
        foreach (array_keys($value) as $key) {
            if (!is_int($key)) {
                return false;
            }
        }
        return true;
    }

    /**
     * Canonical id string for an entry id value: a non-negative int, a
     * digit-string (trimmed, leading zeros normalized away, matching
     * CategoryNameMapper), or an integral float such as 1248.0.
     * Non-integral floats and every other type are rejected.
     */
    private static function normalizeEntryId(mixed $value): ?string
    {
        if (is_int($value)) {
            return $value >= 0 ? (string) $value : null;
        }
        if (is_float($value)) {
            if (!is_finite($value) || floor($value) !== $value
                || $value < 0.0 || $value > (float) PHP_INT_MAX) {
                return null;
            }
            return (string) (int) $value;
        }
        if (!is_string($value)) {
            return null;
        }
        $digits = trim($value);
        if ($digits === '' || !ctype_digit($digits)) {
            return null;
        }
        $digits = ltrim($digits, '0');
        return $digits === '' ? '0' : $digits;
    }

    /** @return array<string, string>|null */
    private static function fetchCategoryMap(): ?array
    {
        $probe = self::vendorCategoryMapDetailed();
        // Union semantics: the remote read is attempted on every cache
        // miss even when the probe already yielded a map, and remote
        // wins on conflicting ids. Either source failing leaves the
        // other's map usable; both failing stays fail-visible (null).
        $remote = self::remoteCategoryMapDetailed();
        $union = $probe['map'] ?? [];
        foreach (($remote['map'] ?? []) as $id => $name) {
            $union[$id] = $name;
        }
        $map = CategoryNameMapper::normalizeMap($union);
        self::writeDiagnostics($probe, $remote, $map === null ? 0 : count($map));
        return $map;
    }

    /**
     * Guarded vendor probe (see class docblock). Any vendor absence,
     * signature mismatch, thrown error or unparsable result yields a
     * null map with a classified outcome; the union in fetchCategoryMap
     * still applies whatever the remote source returned.
     *
     * @return array{map: array<string, string>|null, outcome: string, entries: int, top_keys: list<string>, entry_keys: list<string>}
     */
    private static function vendorCategoryMapDetailed(): array
    {
        $result = ['map' => null, 'outcome' => 'empty', 'entries' => 0, 'top_keys' => [], 'entry_keys' => []];
        try {
            if (!class_exists('JPIODFW_ProductsModel')
                || !method_exists('JPIODFW_ProductsModel', 'GetInstance')
                || !method_exists('JPIODFW_ProductsModel', 'getCategories')) {
                return $result;
            }
            $instanceCall = self::callDiscardingOutputDetailed(
                static fn () => \JPIODFW_ProductsModel::GetInstance()
            );
            if ($instanceCall['threw']) {
                $result['outcome'] = 'throw';
                return $result;
            }
            $model = $instanceCall['value'];
            if (!is_object($model) || !method_exists($model, 'getCategories')) {
                return $result;
            }
            $probeCall = self::callDiscardingOutputDetailed(
                static fn () => $model->getCategories()
            );
            if ($probeCall['threw']) {
                $result['outcome'] = 'throw';
                return $result;
            }
            $raw = $probeCall['value'];
            $result['top_keys'] = self::structuralTopKeys($raw, true);
            $result['entry_keys'] = self::structuralEntryKeys($raw);
            $map = self::normalizeCategoryList($raw);
            if ($map !== null) {
                $result['map'] = $map;
                $result['outcome'] = 'map';
                $result['entries'] = count($map);
                return $result;
            }
            $result['outcome'] = self::unparsableOutcome($raw, true);
            return $result;
        } catch (\Throwable) {
            $result['map'] = null;
            $result['outcome'] = 'throw';
            $result['entries'] = 0;
            return $result;
        }
    }

    /** @return array<string, string>|null */
    private static function vendorCategoryMap(): ?array
    {
        return self::vendorCategoryMapDetailed()['map'] ?? null;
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
        return self::callDiscardingOutputDetailed($call)['value'];
    }

    /**
     * Output-discarding call that also reports whether the callable
     * threw, so diagnostics can tell a vendor throw from a vendor
     * returning null.
     *
     * @return array{value: mixed, threw: bool}
     */
    private static function callDiscardingOutputDetailed(callable $call): array
    {
        $level = ob_get_level();
        ob_start();
        $threw = false;
        try {
            $result = $call();
        } catch (\Throwable) {
            $result = null;
            $threw = true;
        }
        while (ob_get_level() > $level) {
            $before = ob_get_level();
            if (!ob_end_clean() || ob_get_level() >= $before) {
                break;
            }
        }
        return ['value' => $result, 'threw' => $threw];
    }

    /**
     * Remote read of the allowlisted categories endpoint. Bounded
     * timeout, no redirects, TLS enforced, body size capped. The
     * integration token is sent only as a request header.
     *
     * @return array{map: array<string, string>|null, outcome: string, entries: int, top_keys: list<string>, entry_keys: list<string>}
     */
    private static function remoteCategoryMapDetailed(): array
    {
        $result = ['map' => null, 'outcome' => 'http_error', 'entries' => 0, 'top_keys' => [], 'entry_keys' => []];
        try {
            if (!function_exists('wp_remote_get')
                || !function_exists('wp_remote_retrieve_response_code')
                || !function_exists('wp_remote_retrieve_body')
                || !function_exists('is_wp_error')) {
                return $result;
            }
            $token = self::storeToken();
            if ($token === null || $token === '') {
                $result['outcome'] = 'no_token';
                return $result;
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
                return $result;
            }
            $body = wp_remote_retrieve_body($response);
            if (!is_string($body) || strlen($body) > self::MAX_RESPONSE_BYTES) {
                $result['outcome'] = 'parse_null';
                return $result;
            }
            if ($body === '') {
                $result['outcome'] = 'empty';
                return $result;
            }
            $result['top_keys'] = self::structuralTopKeys($body, false);
            $result['entry_keys'] = self::structuralEntryKeys($body);
            $map = self::normalizeCategoryList($body);
            if ($map !== null) {
                $result['map'] = $map;
                $result['outcome'] = 'map';
                $result['entries'] = count($map);
                return $result;
            }
            $result['outcome'] = self::unparsableOutcome($body, false);
            return $result;
        } catch (\Throwable) {
            $result['map'] = null;
            $result['outcome'] = 'throw';
            $result['entries'] = 0;
            return $result;
        }
    }

    /** @return array<string, string>|null */
    private static function remoteCategoryMap(): ?array
    {
        return self::remoteCategoryMapDetailed()['map'] ?? null;
    }

    /**
     * Integration token for a configured token row, via the attested
     * JPIODFW_TokenModel::getTokenById(int) accessor (rows expose
     * ->token). The standalone `new JPIODFW_TokenModel()` path is tried
     * first; when it yields no valid token, the vendor-instance path
     * GetInstance()->TokenModel->getTokenById($id) follows (the shape
     * attested by infra/commerce-proxy/mu-plugins/
     * bakata-dropi-draft-media.php), guarded by class/method/property
     * existence, output-buffered and Throwable-safe. The same token
     * validation is applied to tokens from both paths. Returns null
     * when no candidate row carries a valid token. Never logged.
     */
    private static function storeToken(): ?string
    {
        $candidates = [];
        if (defined('BAKATA_DROPIFY_CATEGORY_TOKEN_ID')) {
            $configured = constant('BAKATA_DROPIFY_CATEGORY_TOKEN_ID');
            if (is_int($configured) || (is_string($configured) && ctype_digit(trim($configured)))) {
                $candidates[] = (int) $configured;
            }
        }
        $candidates[] = self::FALLBACK_TOKEN_ID;
        $candidates = array_values(array_unique($candidates));

        // Standalone model path.
        if (class_exists('JPIODFW_TokenModel')
            && method_exists('JPIODFW_TokenModel', 'getTokenById')) {
            $model = self::callDiscardingOutput(
                static fn () => new \JPIODFW_TokenModel()
            );
            if (is_object($model) && method_exists($model, 'getTokenById')) {
                foreach ($candidates as $id) {
                    if ($id < 1) {
                        continue;
                    }
                    $rows = self::callDiscardingOutput(
                        static fn () => $model->getTokenById($id)
                    );
                    $token = self::validatedTokenFromRows($rows);
                    if ($token !== null) {
                        return $token;
                    }
                }
            }
        }

        // Vendor-instance fallback path.
        if (class_exists('JPIODFW_ProductsModel')
            && method_exists('JPIODFW_ProductsModel', 'GetInstance')) {
            try {
                $instance = self::callDiscardingOutput(
                    static fn () => \JPIODFW_ProductsModel::GetInstance()
                );
                if (!is_object($instance) || !property_exists($instance, 'TokenModel')) {
                    return null;
                }
                $tokenModel = self::callDiscardingOutput(
                    static fn () => $instance->TokenModel
                );
                if (!is_object($tokenModel) || !method_exists($tokenModel, 'getTokenById')) {
                    return null;
                }
                foreach ($candidates as $id) {
                    if ($id < 1) {
                        continue;
                    }
                    $rows = self::callDiscardingOutput(
                        static fn () => $tokenModel->getTokenById($id)
                    );
                    $token = self::validatedTokenFromRows($rows);
                    if ($token !== null) {
                        return $token;
                    }
                }
            } catch (\Throwable) {
                return null;
            }
        }
        return null;
    }

    /** Validated token from the first token row, or null. */
    private static function validatedTokenFromRows(mixed $rows): ?string
    {
        $row = self::firstTokenRow($rows);
        if ($row === null || !isset($row->token)) {
            return null;
        }
        return self::validatedToken($row->token);
    }

    /**
     * Validate a token at consumption: it is sent as a request header,
     * so reject non-strings, empty/whitespace-only values, control
     * characters (CRLF injection) and over-long values; treat them as
     * missing. Applied identically to both token paths.
     */
    private static function validatedToken(mixed $token): ?string
    {
        if (!is_string($token)) {
            return null;
        }
        $token = trim($token);
        if ($token === ''
            || strlen($token) > self::MAX_TOKEN_LENGTH
            || preg_match('/[\x00-\x1f\x7f]/', $token) === 1) {
            return null;
        }
        return $token;
    }

    /**
     * Structural KEY NAMES of the first entry in a raw source result
     * (never values): the same entry list the parser walks is extracted
     * (bare list, int-keyed map, envelope keys, nested envelopes,
     * objects-as-object), then the first entry's key names are taken
     * when it is an array/object. Scalar entries have no keys and yield
     * an empty list. Non-string, empty or over-long key names are
     * skipped and at most 10 are returned.
     *
     * @return list<string>
     */
    private static function structuralEntryKeys(mixed $raw): array
    {
        try {
            $decoded = $raw;
            if (is_string($decoded)) {
                $decoded = json_decode($decoded, true);
            }
            if (is_object($decoded)) {
                $decoded = get_object_vars($decoded);
            }
            if (!is_array($decoded)) {
                return [];
            }
            $list = self::extractCategoryList($decoded);
            if ($list === null || $list === []) {
                return [];
            }
            $first = reset($list);
            if (is_object($first)) {
                $first = get_object_vars($first);
            }
            if (!is_array($first)) {
                return [];
            }
            $keys = [];
            foreach (array_keys($first) as $key) {
                if (!is_string($key) || $key === '' || strlen($key) > 64
                    || in_array($key, $keys, true)) {
                    continue;
                }
                $keys[] = $key;
                if (count($keys) >= 10) {
                    break;
                }
            }
            return $keys;
        } catch (\Throwable) {
            return [];
        }
    }

    /**
     * Structural top-level key NAMES of a raw source result (never
     * values): string keys of an array/object envelope, keys of the
     * decoded JSON top level for a string body, and for the probe also
     * the return type's class name (objects) or the literal 'string'
     * type marker (non-JSON strings). Capped later, at write time.
     *
     * @return list<string>
     */
    private static function structuralTopKeys(mixed $raw, bool $fromProbe): array
    {
        $keys = [];
        if (is_object($raw)) {
            if ($fromProbe) {
                $keys[] = get_class($raw);
            }
            foreach (get_object_vars($raw) as $key => $ignored) {
                if (is_string($key)) {
                    $keys[] = $key;
                }
            }
            return $keys;
        }
        if (is_array($raw)) {
            foreach (array_keys($raw) as $key) {
                if (is_string($key)) {
                    $keys[] = $key;
                }
            }
            return $keys;
        }
        if (is_string($raw)) {
            $decoded = json_decode($raw, true);
            if (is_array($decoded)) {
                foreach (array_keys($decoded) as $key) {
                    if (is_string($key)) {
                        $keys[] = $key;
                    }
                }
                return $keys;
            }
            if ($fromProbe) {
                $keys[] = 'string';
            }
            return $keys;
        }
        return $keys;
    }

    /**
     * Outcome enum for a source whose result did not parse into a map:
     * 'error_string' for a probe string result, 'empty' when an entry
     * list was found but holds no usable entries (or nothing was
     * returned at all), and 'parse_null' when no entry list could be
     * located, an explicit isSuccess=false was sent, or the list
     * exceeds the size bound.
     */
    private static function unparsableOutcome(mixed $raw, bool $fromProbe): string
    {
        if ($fromProbe && is_string($raw)) {
            return 'error_string';
        }
        if ($raw === null) {
            return 'empty';
        }
        $decoded = $raw;
        if (is_string($decoded)) {
            $decoded = json_decode($decoded, true);
        }
        if (is_object($decoded)) {
            $decoded = get_object_vars($decoded);
        }
        if (!is_array($decoded)) {
            return 'parse_null';
        }
        if (($decoded['isSuccess'] ?? null) === false) {
            return 'parse_null';
        }
        $list = self::extractCategoryList($decoded);
        if ($list === null || count($list) > self::MAX_CATEGORIES) {
            return 'parse_null';
        }
        return 'empty';
    }

    /**
     * Merge structural key-name lists from several sources, dropping
     * non-strings, empties and duplicates, capped at 10.
     *
     * @param list<mixed> $sources
     * @return list<string>
     */
    private static function mergeStructuralKeys(array $sources): array
    {
        $keys = [];
        foreach ($sources as $sourceKeys) {
            if (!is_array($sourceKeys)) {
                continue;
            }
            foreach ($sourceKeys as $key) {
                if (!is_string($key) || $key === '' || in_array($key, $keys, true)) {
                    continue;
                }
                $keys[] = $key;
            }
        }
        return array_slice($keys, 0, 10);
    }

    /**
     * Sanitized diagnostics for one cache-miss resolution: per-source
     * outcome enums, entry counts, structural top-level and first-entry
     * key names (merged, deduplicated, capped at 10) and a timestamp.
     * No token values, category names/values, bodies, headers or
     * exception text are ever included. A missing transient API or a
     * failed write must never affect the mapping result.
     *
     * @param array{outcome?: string, entries?: int, top_keys?: mixed, entry_keys?: mixed} $probe
     * @param array{outcome?: string, entries?: int, top_keys?: mixed, entry_keys?: mixed} $remote
     */
    private static function writeDiagnostics(array $probe, array $remote, int $entries): void
    {
        try {
            if (!function_exists('set_transient')) {
                return;
            }
            $topKeys = self::mergeStructuralKeys([
                $probe['top_keys'] ?? [],
                $remote['top_keys'] ?? [],
            ]);
            $entryKeys = self::mergeStructuralKeys([
                $probe['entry_keys'] ?? [],
                $remote['entry_keys'] ?? [],
            ]);
            set_transient(self::DIAG_TRANSIENT, [
                'probe_outcome' => (string) ($probe['outcome'] ?? 'empty'),
                'remote_outcome' => (string) ($remote['outcome'] ?? 'empty'),
                'entries' => $entries,
                'entries_count' => $entries,
                'probe_entries' => (int) ($probe['entries'] ?? 0),
                'remote_entries' => (int) ($remote['entries'] ?? 0),
                'top_keys' => $topKeys,
                'entry_keys' => $entryKeys,
                'ts' => time(),
            ], self::TRANSIENT_TTL);
        } catch (\Throwable) {
            // Diagnostics are best-effort only.
        }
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

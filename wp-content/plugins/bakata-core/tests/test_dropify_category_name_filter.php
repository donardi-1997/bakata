<?php
declare(strict_types=1);
// Standalone: WordPress and vendor classes are stubs; no network.
// Run: php wp-content/plugins/bakata-core/tests/test_dropify_category_name_filter.php

class WP_Error {}

$GLOBALS['transients'] = [];
$GLOBALS['transient_sets'] = [];
$GLOBALS['filters'] = [];
$GLOBALS['remote_calls'] = [];
$GLOBALS['remote_code'] = 200;
$GLOBALS['remote_error'] = false;
$GLOBALS['remote_body'] = '';
$GLOBALS['token_fixture'] = 'fixture-token-canary';
$GLOBALS['token_echo'] = false;
$GLOBALS['token_ctor_throws'] = false;
$GLOBALS['singleton_token_fixture'] = null;
$GLOBALS['singleton_token_echo'] = false;

function add_filter(...$args) { $GLOBALS['filters'][] = $args; return true; }
function get_transient($key) { return $GLOBALS['transients'][$key] ?? false; }
function set_transient($key, $value, $ttl = 0) {
    $GLOBALS['transients'][$key] = $value;
    $GLOBALS['transient_sets'][] = [$key, $value, $ttl];
    return true;
}
function wp_remote_get($url, $args = []) {
    $GLOBALS['remote_calls'][] = [$url, $args];
    if ($GLOBALS['remote_error']) {
        return new WP_Error();
    }
    return ['response' => ['code' => $GLOBALS['remote_code']], 'body' => $GLOBALS['remote_body']];
}
function wp_remote_retrieve_response_code($response) { return $response['response']['code']; }
function wp_remote_retrieve_body($response) { return $response['body']; }
function is_wp_error($value) { return $value instanceof WP_Error; }

// Attested vendor accessor shape: rows expose ->id/->store/->token.
class JPIODFW_TokenModel
{
    public function __construct()
    {
        if (!empty($GLOBALS['token_echo'])) {
            echo 'TOKEN-CTOR-NOISE-THAT-MUST-NOT-LEAK';
        }
        if (!empty($GLOBALS['token_ctor_throws'])) {
            throw new RuntimeException('token ctor failure');
        }
    }

    public function getTokenById($id)
    {
        return (int) $id === 2
            ? [(object) ['id' => 2, 'store' => 'Fixture', 'token' => $GLOBALS['token_fixture']]]
            : [];
    }
}
// Vendor-instance token model stub, reached only through
// JPIODFW_ProductsModel::GetInstance()->TokenModel when the standalone
// path above yields no valid token. Null fixture = no token (default),
// so earlier cases are unaffected.
class FakeSingletonTokenModel
{
    public function getTokenById($id)
    {
        if (!empty($GLOBALS['singleton_token_echo'])) {
            echo 'SINGLETON-TOKEN-NOISE-THAT-MUST-NOT-LEAK';
        }
        $fixture = $GLOBALS['singleton_token_fixture'] ?? null;
        if ($fixture === null) {
            return [];
        }
        return (int) $id === 2
            ? [(object) ['id' => 2, 'store' => 'Fixture', 'token' => $fixture]]
            : [];
    }
}
// ProductsModel stub. Default mode 'unavailable' makes the probe return
// null (the pre-existing cases above relied on the class being absent;
// the probe now no-ops equivalently and the remote read takes over via
// the union). Modes exist for the union/token-fallback cases below.
class JPIODFW_ProductsModel
{
    public static string $mode = 'unavailable';
    public static bool $echoInstance = false;
    public static bool $throwInstance = false;
    private static ?self $instance = null;
    public $TokenModel = null;

    public static function GetInstance(): self
    {
        if (self::$echoInstance) {
            echo 'INSTANCE-NOISE-THAT-MUST-NOT-LEAK';
        }
        if (self::$throwInstance) {
            throw new RuntimeException('instance failure');
        }
        $instance = self::$instance ??= new self();
        $instance->TokenModel ??= new FakeSingletonTokenModel();
        return $instance;
    }

    public function getCategories()
    {
        return match (self::$mode) {
            'ok', 'union-probe' => ['objects' => [['id' => 1, 'name' => 'Hogar']]],
            'throw' => throw new RuntimeException('probe failure'),
            default => null,
        };
    }
}

require dirname(__DIR__) . '/src/Commerce/CategoryNameMapper.php';
require dirname(__DIR__) . '/src/Commerce/DropifyCategoryNameFilter.php';

use Bakata\Core\Commerce\CategoryNameMapper as M;
use Bakata\Core\Commerce\DropifyCategoryNameFilter as F;

$cases = 0;
function ck($yes, $msg) {
    global $cases;
    ++$cases;
    if (!$yes) {
        throw new RuntimeException($msg);
    }
}
function countingProvider($result, &$calls) {
    return static function () use ($result, &$calls) {
        ++$calls;
        return $result;
    };
}

$map = ['1247' => 'Bisutería', '1248' => 'Ropa Deportiva', '1' => 'Hogar'];

// 1. Numeric id mapped via provider; other keys untouched and in order.
$calls = 0;
$mapper = new M(countingProvider($map, $calls));
$in = ['startData' => 0, 'category' => ['1248'], 'pageSize' => 10];
ck($mapper->apply($in) === ['startData' => 0, 'category' => ['Ropa Deportiva'], 'pageSize' => 10], 'numeric mapped');
ck($calls === 1, 'provider called once');

// 2. Name passthrough: unchanged and provider never consulted.
$calls = 0;
$mapper = new M(countingProvider($map, $calls));
$in = ['category' => ['Bisutería']];
ck($mapper->apply($in) === $in && $calls === 0, 'name passthrough without provider');

// 3. Unmapped id stays byte-unchanged (fail-visible zero rows).
$in = ['category' => ['9999'], 'pageSize' => 10];
ck($mapper->apply($in) === $in, 'unmapped id unchanged');

// 4. Missing category key: no-op even when context carries a raw value.
$calls = 0;
$mapper = new M(countingProvider($map, $calls));
$in = ['pageSize' => 10];
ck($mapper->apply($in, ['category' => '1248']) === $in && $calls === 0, 'missing key no-op');

// 5. Provider failure modes all leave the payload unchanged.
$in = ['category' => ['1248']];
foreach ([
    static fn () => throw new RuntimeException('boom'),
    static fn () => null,
    static fn () => [],
    static fn () => 'garbage',
    static fn () => 42,
    static fn () => ['x' => 'y'],
] as $provider) {
    ck((new M($provider))->apply($in) === $in, 'provider failure unchanged');
}

// 6. Multi-element array: map each numeric element, keep names/unmapped.
$calls = 0;
$mapper = new M(countingProvider($map, $calls));
ck(
    $mapper->apply(['category' => ['1248', 'Bisutería', '1247', '9999']])
        === ['category' => ['Ropa Deportiva', 'Bisutería', 'Bisutería', '9999']],
    'multi-element mapping'
);
ck($calls === 1, 'multi-element provider called once');

// 7. Empty-string elements: kept as-is; alone they never trigger provider.
$calls = 0;
$mapper = new M(countingProvider($map, $calls));
ck($mapper->apply(['category' => ['']]) === ['category' => ['']] && $calls === 0, 'empty string alone no-op');
ck($mapper->apply(['category' => ['', '1248']]) === ['category' => ['', 'Ropa Deportiva']], 'empty string preserved beside mapped id');

// 8. Int elements, leading zeros and padded ids are numeric category ids.
ck($mapper->apply(['category' => [1248]]) === ['category' => ['Ropa Deportiva']], 'int id mapped');
ck($mapper->apply(['category' => ['01248']]) === ['category' => ['Ropa Deportiva']], 'leading-zero id mapped');
ck($mapper->apply(['category' => [' 1248 ']]) === ['category' => ['Ropa Deportiva']], 'padded id mapped');
ck($mapper->apply(['category' => ['0']]) === ['category' => ['0']], 'zero id unmapped unchanged');

// 9. Non-array category value: defensive no-op, provider not consulted.
$calls = 0;
$mapper = new M(countingProvider($map, $calls));
ck($mapper->apply(['category' => '1248']) === ['category' => '1248'] && $calls === 0, 'scalar category unchanged');

// 10. Pure applyMap edge cases.
ck(M::applyMap($in, null) === $in, 'applyMap null map');
ck(M::applyMap($in, []) === $in, 'applyMap empty map');
ck(M::applyMap(['pageSize' => 10], $map) === ['pageSize' => 10], 'applyMap missing key');

// 11. normalizeMap validation.
ck(M::normalizeMap(null) === null && M::normalizeMap([]) === null && M::normalizeMap('x') === null, 'normalizeMap invalid inputs');
// Note: int 1248 and string '1248' are the same PHP array key, so the
// literal itself dedups before normalizeMap runs; first-wins on
// duplicate ids is covered by the parser cases below.
ck(
    M::normalizeMap([1248 => 'Ropa Deportiva', '01247' => 'Bisutería', 'x' => 'drop', '9' => '', '8' => 42])
        === ['1248' => 'Ropa Deportiva', '1247' => 'Bisutería'],
    'normalizeMap keys/values'
);

// --- Subscriber: registration, remote fetch, transient cache. ---

F::register();
ck(
    $GLOBALS['filters'] === [['wc_dropi_products_request_data', [F::class, 'filter'], 10, 2]],
    'filter registered with producer signature'
);

$GLOBALS['remote_body'] = json_encode([
    'isSuccess' => true,
    'objects' => [
        ['id' => 1247, 'name' => 'Bisutería'],
        ['id' => 1248, 'name' => 'Ropa Deportiva'],
        ['id' => 1, 'name' => 'Hogar'],
    ],
], JSON_UNESCAPED_UNICODE);

$out = F::filter(
    ['category' => ['1248'], 'pageSize' => 10],
    ['category' => '1248', 'have_stock' => null, 'have_description' => null]
);
ck($out === ['category' => ['Ropa Deportiva'], 'pageSize' => 10], 'subscriber maps numeric id');
ck(count($GLOBALS['remote_calls']) === 1, 'one remote categories read');
[$url, $args] = $GLOBALS['remote_calls'][0];
ck($url === 'https://api.dropi.co/integrations/categories/', 'categories endpoint');
ck(($args['headers']['dropi-integration-key'] ?? '') === 'fixture-token-canary', 'integration key header from TokenModel');
ck(($args['headers']['Accept'] ?? '') === 'application/json', 'accept header');
ck(($args['timeout'] ?? null) === 10 && ($args['redirection'] ?? null) === 0
    && ($args['sslverify'] ?? null) === true, 'bounded hardened request args');
ck(!str_contains(json_encode($out), 'canary') && !str_contains(json_encode($GLOBALS['transient_sets']), 'canary'), 'token never in result or cache');
// Changed expectation: a cache-miss resolution now also writes the
// sanitized diagnostics transient (first), then the map cache. It used
// to write only the map transient.
ck(count($GLOBALS['transient_sets']) === 2, 'map cached once and diag written once');
[$dKey, $dPayload, $dTtl] = $GLOBALS['transient_sets'][0];
ck($dKey === F::DIAG_TRANSIENT && $dKey === 'bakata_dropi_category_diag_v1' && $dTtl === 3600
    && is_array($dPayload)
    && ($dPayload['probe_outcome'] ?? null) === 'empty'
    && ($dPayload['remote_outcome'] ?? null) === 'map'
    && ($dPayload['entries_count'] ?? null) === 3
    && in_array('objects', $dPayload['top_keys'] ?? [], true)
    && in_array('isSuccess', $dPayload['top_keys'] ?? [], true), 'diag transient outcomes/counts/top keys');
[$tKey, $tMap, $tTtl] = $GLOBALS['transient_sets'][1];
ck($tKey === F::TRANSIENT && $tTtl === 3600
    && $tMap === ['1247' => 'Bisutería', '1248' => 'Ropa Deportiva', '1' => 'Hogar'], 'transient key/map/TTL <= 3600');

// Second load: transient hit, no further remote read, no diag rewrite.
$out = F::filter(['category' => ['1247']]);
ck($out === ['category' => ['Bisutería']] && count($GLOBALS['remote_calls']) === 1
    && count($GLOBALS['transient_sets']) === 2, 'transient hit avoids remote read and diag rewrite');

// Name filter: unchanged, still no remote read.
$out = F::filter(['category' => ['Bisutería']]);
ck($out === ['category' => ['Bisutería']] && count($GLOBALS['remote_calls']) === 1, 'name passthrough via subscriber');

// Remote failure: payload unchanged. Changed expectation: the failure
// is still never cached as a map, but each cache-miss attempt now
// writes a diagnostics transient (2 attempts = 2 diag writes).
$GLOBALS['transients'] = [];
$GLOBALS['remote_error'] = true;
$setsBefore = count($GLOBALS['transient_sets']);
$callsBefore = count($GLOBALS['remote_calls']);
$out = F::filter(['category' => ['1248']]);
ck($out === ['category' => ['1248']], 'transport failure fail-visible');
$out = F::filter(['category' => ['1248']]);
ck(count($GLOBALS['remote_calls']) === $callsBefore + 2
    && count($GLOBALS['transient_sets']) === $setsBefore + 2
    && !isset($GLOBALS['transients'][F::TRANSIENT])
    && ($GLOBALS['transients'][F::DIAG_TRANSIENT]['remote_outcome'] ?? null) === 'http_error',
    'failures not cached as map, diag still written');

// Non-200 response: unchanged.
$GLOBALS['remote_error'] = false;
$GLOBALS['remote_code'] = 401;
$GLOBALS['remote_body'] = '';
ck(F::filter(['category' => ['1248']]) === ['category' => ['1248']], 'HTTP 401 unchanged');
$GLOBALS['remote_code'] = 200;

// Non-array payload passes through untouched.
ck(F::filter('raw') === 'raw' && F::filter(null) === null, 'non-array payload passthrough');

// categoryMap() with injected fetcher: caches success, never failure.
// (The injected fetcher bypasses the real probe/remote resolution, so
// no diagnostics transient is written on this seam.)
$GLOBALS['transients'] = [];
$setsBefore = count($GLOBALS['transient_sets']);
$fetchCalls = 0;
$fetcher = static function () use (&$fetchCalls) { ++$fetchCalls; return ['5' => 'Cinco']; };
ck(F::categoryMap($fetcher) === ['5' => 'Cinco'] && $fetchCalls === 1, 'injected fetcher map');
ck(F::categoryMap($fetcher) === ['5' => 'Cinco'] && $fetchCalls === 1, 'injected fetcher cached');
ck(count($GLOBALS['transient_sets']) === $setsBefore + 1, 'injected fetcher cached once');
$GLOBALS['transients'] = [];
ck(F::categoryMap(static fn () => null) === null
    && count($GLOBALS['transient_sets']) === $setsBefore + 1, 'injected failure not cached');

// --- Categories payload parser. ---

ck(F::normalizeCategoryList(['objects' => [['id' => 1248, 'name' => 'Ropa Deportiva']]])
    === ['1248' => 'Ropa Deportiva'], 'parser envelope objects');
ck(F::normalizeCategoryList([['id' => '1247', 'name' => 'Bisutería']])
    === ['1247' => 'Bisutería'], 'parser bare list');
ck(F::normalizeCategoryList(['data' => [['category_id' => 3, 'name' => 'Tres']]])
    === ['3' => 'Tres'], 'parser data list + category_id');
ck(F::normalizeCategoryList('{"objects":[{"id":4,"name":"Cuatro"}]}')
    === ['4' => 'Cuatro'], 'parser JSON string');
ck(F::normalizeCategoryList((object) [
    'isSuccess' => true,
    'objects' => [(object) ['id' => 5, 'name' => 'Cinco']],
]) === ['5' => 'Cinco'], 'parser object envelope');
ck(F::normalizeCategoryList(['isSuccess' => false, 'objects' => [['id' => 5, 'name' => 'Cinco']]]) === null, 'parser isSuccess false');
ck(F::normalizeCategoryList(['objects' => [
    ['id' => 5],
    ['name' => 'SinId'],
    ['id' => 6, 'name' => '  '],
    ['id' => 7, 'name' => '1234'],
    ['id' => 8, 'name' => 'Ocho'],
]]) === ['8' => 'Ocho'], 'parser skips invalid entries');
ck(F::normalizeCategoryList(['objects' => [
    ['id' => 5, 'name' => 'Primero'],
    ['id' => 5, 'name' => 'Segundo'],
]]) === ['5' => 'Primero'], 'parser duplicate id first wins');
ck(F::normalizeCategoryList(['objects' => []]) === null, 'parser empty list');
ck(F::normalizeCategoryList('not json') === null && F::normalizeCategoryList(42) === null, 'parser garbage');
$big = ['objects' => []];
for ($i = 1; $i <= 1001; ++$i) {
    $big['objects'][] = ['id' => $i, 'name' => 'Cat ' . $i];
}
ck(F::normalizeCategoryList($big) === null, 'parser oversized list rejected');

// --- Parser widening: id/name key spellings, envelopes, id types. ---
// No live shape is attested for either source; every tolerated key
// spelling and envelope variant must parse, with all bounds above kept.
foreach (['id', 'category_id', 'id_category', 'term_id', 'ID', 'cod', 'code'] as $idKey) {
    ck(F::normalizeCategoryList([[$idKey => 10, 'name' => 'Diez']]) === ['10' => 'Diez'], "parser id key {$idKey}");
}
foreach (['name', 'label', 'nombre', 'title', 'category_name'] as $nameKey) {
    ck(F::normalizeCategoryList([['id' => 20, $nameKey => 'Veinte']]) === ['20' => 'Veinte'], "parser name key {$nameKey}");
}
// First present key wins, in the documented priority order (not array order).
ck(F::normalizeCategoryList([['code' => 99, 'id' => 10, 'name' => 'Diez']]) === ['10' => 'Diez'], 'parser id priority id over code');
ck(F::normalizeCategoryList([['id_category' => 11, 'category_id' => 12, 'name' => 'Doce']]) === ['12' => 'Doce'], 'parser id priority category_id over id_category');
ck(F::normalizeCategoryList([['id' => 21, 'label' => 'Wrong', 'name' => 'Right']]) === ['21' => 'Right'], 'parser name priority name over label');
ck(F::normalizeCategoryList([['id' => 22, 'category_name' => 'Wrong', 'title' => 'RightTitle']]) === ['22' => 'RightTitle'], 'parser name priority title over category_name');
// Envelope variants, including nested data.* and stdClass shapes.
ck(F::normalizeCategoryList(['categories' => [['term_id' => 30, 'label' => 'Treinta']]]) === ['30' => 'Treinta'], 'parser envelope categories');
ck(F::normalizeCategoryList(['results' => [['cod' => 31, 'nombre' => 'TreintaYUno']]]) === ['31' => 'TreintaYUno'], 'parser envelope results');
ck(F::normalizeCategoryList(['items' => [['code' => 32, 'title' => 'TreintaYDos']]]) === ['32' => 'TreintaYDos'], 'parser envelope items');
ck(F::normalizeCategoryList(['data' => ['objects' => [['id' => 33, 'name' => 'T33']]]]) === ['33' => 'T33'], 'parser nested data.objects');
ck(F::normalizeCategoryList(['data' => ['categories' => [['id' => 34, 'category_name' => 'T34']]]]) === ['34' => 'T34'], 'parser nested data.categories');
ck(F::normalizeCategoryList(['data' => ['items' => [['ID' => 35, 'name' => 'T35']]]]) === ['35' => 'T35'], 'parser nested data.items');
ck(F::normalizeCategoryList(['data' => (object) ['objects' => [(object) ['id_category' => 36, 'nombre' => 'T36']]]])
    === ['36' => 'T36'], 'parser nested stdClass data envelope');
ck(F::normalizeCategoryList((object) ['objects' => (object) [
    (object) ['id' => 37, 'name' => 'T37'],
    (object) ['term_id' => 38, 'label' => 'T38'],
]]) === ['37' => 'T37', '38' => 'T38'], 'parser stdClass envelope with objects-as-object enumerated');
ck(F::normalizeCategoryList(['objects' => (object) [5 => ['id' => 39, 'name' => 'T39'], 9 => ['code' => 40, 'title' => 'T40']]])
    === ['39' => 'T39', '40' => 'T40'], 'parser non-sequential objects-as-object values enumerated');
ck(F::normalizeCategoryList(['objects' => (object) ['first' => ['id' => 43, 'name' => 'T43'], 'second' => ['cod' => 44, 'label' => 'T44']]])
    === ['43' => 'T43', '44' => 'T44'], 'parser string-keyed objects-as-object values enumerated');
ck(F::normalizeCategoryList('{"objects":{"a":{"id":45,"name":"T45"},"b":{"cod":46,"label":"T46"}}}')
    === ['45' => 'T45', '46' => 'T46'], 'parser JSON objects-as-object values enumerated');
ck(F::normalizeCategoryList((object) ['x' => (object) ['id' => 47, 'name' => 'T47'], 'y' => ['term_id' => 48, 'nombre' => 'T48']])
    === ['47' => 'T47', '48' => 'T48'], 'parser bare stdClass entry map enumerated');
ck(F::normalizeCategoryList('{"categories":[{"term_id":41,"label":"T41"}]}') === ['41' => 'T41'], 'parser JSON categories envelope');
ck(F::normalizeCategoryList(['data' => ['isSuccess' => false, 'objects' => [['id' => 42, 'name' => 'T42']]]]) === null, 'parser nested isSuccess false rejected');
// Id value types: integral float accepted, non-integral rejected.
ck(F::normalizeCategoryList([['id' => 1248.0, 'name' => 'Ropa Deportiva']]) === ['1248' => 'Ropa Deportiva'], 'parser integral-float id');
ck(F::normalizeCategoryList('{"objects":[{"id":1248.0,"name":"Ropa Deportiva"}]}') === ['1248' => 'Ropa Deportiva'], 'parser JSON integral-float id');
ck(F::normalizeCategoryList(['objects' => [
    ['id' => 1248.5, 'name' => 'BadFloat'],
    ['id' => 43, 'name' => 'Hermano'],
]]) === ['43' => 'Hermano'], 'parser non-integral-float id rejected, sibling kept');
ck(F::normalizeCategoryList([['id' => 1248.5, 'name' => 'BadFloat']]) === null, 'parser sole non-integral-float id yields null');
// Mixed-shape entries in one list map what they can.
ck(F::normalizeCategoryList(['objects' => [
    ['id' => 51, 'name' => 'OldShape'],
    ['category_id' => '52', 'label' => 'RightNewKeys'],
    ['id_category' => 53, 'nombre' => 'IdCategoryNombre'],
    (object) ['term_id' => '054', 'title' => 'StdClassEntry'],
    ['cod' => 55, 'category_name' => 'CodCategoryName'],
    ['ID' => 56.0, 'name' => 'UpperIdFloat'],
]]) === ['51' => 'OldShape', '52' => 'RightNewKeys', '53' => 'IdCategoryNombre', '54' => 'StdClassEntry', '55' => 'CodCategoryName', '56' => 'UpperIdFloat'],
    'parser mixed-shape entries map what they can');
// Bounds still apply under the new key spellings.
ck(F::normalizeCategoryList([['term_id' => 60, 'label' => "Bad\x01Name"], ['term_id' => 61, 'label' => 'Good']])
    === ['61' => 'Good'], 'parser control-char name under new keys rejected');
ck(F::normalizeCategoryList([['term_id' => 62, 'nombre' => '1234'], ['term_id' => 63, 'nombre' => 'Bueno']])
    === ['63' => 'Bueno'], 'parser digit-only name under new keys rejected');
ck(F::normalizeCategoryList([['code' => 64, 'title' => str_repeat('a', 201)], ['code' => 65, 'title' => str_repeat('b', 200)]])
    === ['65' => str_repeat('b', 200)], 'parser over-long name under new keys rejected, 200 kept');

// --- Token validation at consumption (remote path). ---
$GLOBALS['remote_error'] = false;
$GLOBALS['remote_code'] = 200;
$GLOBALS['remote_body'] = json_encode([
    'isSuccess' => true,
    'objects' => [
        ['id' => 1247, 'name' => 'Bisutería'],
        ['id' => 1248, 'name' => 'Ropa Deportiva'],
        ['id' => 1, 'name' => 'Hogar'],
    ],
], JSON_UNESCAPED_UNICODE);

foreach ([
    'CRLF' => "fixture\r\nInjected: yes",
    'control-char' => "fixture\x01token",
    'DEL-char' => "fixture\x7ftoken",
    'over-long' => str_repeat('a', 1025),
    'whitespace-only' => " \t ",
] as $label => $badToken) {
    $GLOBALS['transients'] = [];
    $GLOBALS['token_fixture'] = $badToken;
    $callsBefore = count($GLOBALS['remote_calls']);
    $out = F::filter(['category' => ['1248']]);
    ck($out === ['category' => ['1248']], "invalid token ({$label}) fail-visible");
    ck(count($GLOBALS['remote_calls']) === $callsBefore, "invalid token ({$label}) never sent");
}

// Boundary: exactly 1024 chars is accepted and sent as the header.
$GLOBALS['token_fixture'] = str_repeat('b', 1024);
$GLOBALS['transients'] = [];
$out = F::filter(['category' => ['1248']]);
ck($out === ['category' => ['Ropa Deportiva']], '1024-char token accepted');
[$lastUrl, $lastArgs] = $GLOBALS['remote_calls'][count($GLOBALS['remote_calls']) - 1];
ck(($lastArgs['headers']['dropi-integration-key'] ?? '') === str_repeat('b', 1024), 'boundary token sent as header');
$GLOBALS['token_fixture'] = 'fixture-token-canary';

// TokenModel construction output is discarded; a throwing constructor
// yields no token (null path) and no leaked output.
$GLOBALS['transients'] = [];
$GLOBALS['token_echo'] = true;
ob_start();
$out = F::filter(['category' => ['1248']]);
$leaked = ob_get_clean();
ck($out === ['category' => ['Ropa Deportiva']] && $leaked === '', 'TokenModel ctor echo discarded, remote proceeds');
$GLOBALS['transients'] = [];
$GLOBALS['token_ctor_throws'] = true;
$callsBefore = count($GLOBALS['remote_calls']);
ob_start();
$out = F::filter(['category' => ['1248']]);
$leaked = ob_get_clean();
ck($out === ['category' => ['1248']] && $leaked === '', 'TokenModel ctor throw fail-visible, no leak');
ck(count($GLOBALS['remote_calls']) === $callsBefore, 'TokenModel ctor throw sends no request');
$GLOBALS['token_echo'] = false;
$GLOBALS['token_ctor_throws'] = false;

// --- Transient-path normalizeMap hardening. ---
// The remote stub fails here, so any mapping must come from the
// (poisoned) transient after normalization.
$GLOBALS['remote_error'] = true;

// Object values are dropped; a valid string sibling is kept.
$GLOBALS['transients'] = [F::TRANSIENT => [
    '1248' => (object) ['name' => 'Ropa Deportiva'],
    '1247' => 'Bisutería',
]];
ck(F::filter(['category' => ['1247']]) === ['category' => ['Bisutería']], 'transient object value dropped, sibling kept');
ck(F::filter(['category' => ['1248']]) === ['category' => ['1248']], 'transient object value not applied');

// More than 1000 valid entries: first 1000 kept, excess dropped.
$bigMap = [];
for ($i = 1; $i <= 1001; ++$i) {
    $bigMap[(string) $i] = 'Cat ' . $i;
}
$GLOBALS['transients'] = [F::TRANSIENT => $bigMap];
$normalized = F::categoryMap();
ck($normalized !== null && count($normalized) === 1000, 'transient >1000 capped at 1000 valid entries');
ck(($normalized['1'] ?? null) === 'Cat 1' && !isset($normalized['1001']), 'transient cap keeps first siblings, drops excess');
ck(F::filter(['category' => ['1']]) === ['category' => ['Cat 1']], 'transient capped map still maps sibling');
ck(F::filter(['category' => ['1001']]) === ['category' => ['1001']], 'transient excess entry dropped fail-visible');

// Digit-only name dropped (it would be sent back as another id).
$GLOBALS['transients'] = [F::TRANSIENT => ['1248' => '9999', '1247' => 'Bisutería']];
ck(F::filter(['category' => ['1247']]) === ['category' => ['Bisutería']], 'transient digit-only name dropped, sibling kept');
ck(F::filter(['category' => ['1248']]) === ['category' => ['1248']], 'transient digit-only name not applied');

// Control-character names dropped.
$GLOBALS['transients'] = [F::TRANSIENT => [
    '1248' => "Ropa\x1fDeportiva",
    '1' => "Hogar\x7f",
    '9' => "Bad\x00Name",
    '1247' => 'Bisutería',
]];
ck(F::filter(['category' => ['1247']]) === ['category' => ['Bisutería']], 'transient control-char name dropped, sibling kept');
ck(F::filter(['category' => ['1248']]) === ['category' => ['1248']], 'transient control-char name not applied');

// Over-long name dropped; exactly 200 chars kept.
$GLOBALS['transients'] = [F::TRANSIENT => [
    '1248' => str_repeat('a', 201),
    '1' => str_repeat('b', 200),
    '1247' => 'Bisutería',
]];
ck(F::filter(['category' => ['1247']]) === ['category' => ['Bisutería']], 'transient over-long name dropped, sibling kept');
ck(F::filter(['category' => ['1248']]) === ['category' => ['1248']], 'transient over-long name not applied');
ck(F::filter(['category' => ['1']]) === ['category' => [str_repeat('b', 200)]], 'transient 200-char name kept');

// All-invalid transient: null map, payload byte-unchanged (fail-visible).
$GLOBALS['transients'] = [F::TRANSIENT => [
    '1248' => (object) ['name' => 'Ropa Deportiva'],
    '1247' => '1234',
    '1' => "Bad\x01Name",
    '9' => str_repeat('a', 201),
    'x' => 'drop',
]];
ck(F::categoryMap() === null, 'all-invalid transient yields null');
ck(F::filter(['category' => ['1248']]) === ['category' => ['1248']], 'all-invalid transient payload unchanged');

// --- Token singleton fallback: GetInstance()->TokenModel. ---
// Standalone stub yields no token (empty fixture); the singleton stub
// yields a valid token, so the remote read proceeds with it. Echoed
// noise from both GetInstance and the singleton accessor is discarded.
JPIODFW_ProductsModel::$mode = 'unavailable';
$GLOBALS['remote_error'] = false;
$GLOBALS['remote_code'] = 200;
$GLOBALS['token_fixture'] = '';
$GLOBALS['singleton_token_fixture'] = 'singleton-token-canary-value';
$GLOBALS['singleton_token_echo'] = true;
JPIODFW_ProductsModel::$echoInstance = true;
$GLOBALS['transients'] = [];
$callsBefore = count($GLOBALS['remote_calls']);
ob_start();
$out = F::filter(['category' => ['1248']]);
$leaked = ob_get_clean();
ck($out === ['category' => ['Ropa Deportiva']] && $leaked === '', 'singleton fallback token maps, vendor echo discarded');
ck(count($GLOBALS['remote_calls']) === $callsBefore + 1, 'singleton fallback proceeds to remote read');
[$lastUrl, $lastArgs] = $GLOBALS['remote_calls'][count($GLOBALS['remote_calls']) - 1];
ck(($lastArgs['headers']['dropi-integration-key'] ?? '') === 'singleton-token-canary-value', 'singleton token sent as header');
$diag = $GLOBALS['transients'][F::DIAG_TRANSIENT] ?? null;
ck(is_array($diag) && !str_contains(json_encode($diag), 'singleton-token-canary-value'), 'singleton token never in diag payload');
JPIODFW_ProductsModel::$echoInstance = false;
$GLOBALS['singleton_token_echo'] = false;

// CRLF token from the singleton path is rejected exactly like the
// standalone path: no request is sent and the payload is unchanged.
$GLOBALS['singleton_token_fixture'] = "bad\r\nInjected: yes";
$GLOBALS['transients'] = [];
$callsBefore = count($GLOBALS['remote_calls']);
$out = F::filter(['category' => ['1248']]);
ck($out === ['category' => ['1248']], 'CRLF singleton token fail-visible');
ck(count($GLOBALS['remote_calls']) === $callsBefore, 'CRLF singleton token never sent');
$diag = $GLOBALS['transients'][F::DIAG_TRANSIENT] ?? null;
ck(is_array($diag) && ($diag['remote_outcome'] ?? null) === 'no_token'
    && !str_contains(json_encode($diag), 'Injected'), 'CRLF singleton token yields no_token diag without token data');
$GLOBALS['singleton_token_fixture'] = null;
$GLOBALS['token_fixture'] = 'fixture-token-canary';

// --- Union resolution: probe + remote collected, remote wins. ---
// Probe {1: Hogar} + remote {2: Mascotas, 1: Cocina} => {1: Cocina, 2: Mascotas}.
JPIODFW_ProductsModel::$mode = 'union-probe';
$GLOBALS['remote_error'] = false;
$GLOBALS['remote_code'] = 200;
$GLOBALS['remote_body'] = json_encode([
    'isSuccess' => true,
    'objects' => [
        ['id' => 2, 'name' => 'Mascotas'],
        ['id' => 1, 'name' => 'Cocina'],
    ],
], JSON_UNESCAPED_UNICODE);
$GLOBALS['transients'] = [];
$callsBefore = count($GLOBALS['remote_calls']);
$out = F::filter(['category' => ['1', '2']]);
ck($out === ['category' => ['Cocina', 'Mascotas']], 'union remote wins conflict');
ck(count($GLOBALS['remote_calls']) === $callsBefore + 1, 'remote attempted even though probe yielded a map');
ck(($GLOBALS['transients'][F::TRANSIENT] ?? null) === ['1' => 'Cocina', '2' => 'Mascotas'], 'union map cached with remote winning');
$diag = $GLOBALS['transients'][F::DIAG_TRANSIENT] ?? null;
ck(is_array($diag)
    && ($diag['probe_outcome'] ?? null) === 'map'
    && ($diag['remote_outcome'] ?? null) === 'map'
    && ($diag['entries_count'] ?? null) === 2
    && ($diag['probe_entries'] ?? null) === 1
    && ($diag['remote_entries'] ?? null) === 2
    && in_array('objects', $diag['top_keys'] ?? [], true), 'union diag records both sources map outcomes');

// Probe-only success: a remote failure does not break the probe map.
JPIODFW_ProductsModel::$mode = 'ok';
$GLOBALS['remote_error'] = true;
$GLOBALS['transients'] = [];
$callsBefore = count($GLOBALS['remote_calls']);
$out = F::filter(['category' => ['1']]);
ck($out === ['category' => ['Hogar']], 'probe map used when remote fails');
ck(count($GLOBALS['remote_calls']) === $callsBefore + 1, 'remote attempted alongside probe success');
ck(($GLOBALS['transients'][F::TRANSIENT] ?? null) === ['1' => 'Hogar'], 'probe-only map cached');
$diag = $GLOBALS['transients'][F::DIAG_TRANSIENT] ?? null;
ck(is_array($diag)
    && ($diag['probe_outcome'] ?? null) === 'map'
    && ($diag['remote_outcome'] ?? null) === 'http_error'
    && ($diag['entries_count'] ?? null) === 1, 'probe-only diag records remote http_error');

// Both sources fail: fail-visible null, no map cached, diag records both.
JPIODFW_ProductsModel::$mode = 'throw';
$GLOBALS['remote_error'] = true;
$GLOBALS['transients'] = [];
ck(F::categoryMap() === null, 'both sources fail yields null');
ck(!isset($GLOBALS['transients'][F::TRANSIENT]), 'both-fail result never cached as map');
$diag = $GLOBALS['transients'][F::DIAG_TRANSIENT] ?? null;
ck(is_array($diag)
    && ($diag['probe_outcome'] ?? null) === 'throw'
    && ($diag['remote_outcome'] ?? null) === 'http_error'
    && ($diag['entries_count'] ?? null) === 0
    && !str_contains(json_encode($diag), 'fixture-token-canary'), 'both-fail diag records both outcomes, no token');
ck(F::filter(['category' => ['1']]) === ['category' => ['1']], 'both-fail payload unchanged');
JPIODFW_ProductsModel::$mode = 'unavailable';
$GLOBALS['remote_error'] = false;

// --- Sanitized diagnostics: outcomes/counts/key names only. ---
// A canary category name and a canary token travel through a successful
// resolution; neither may ever appear in the diag payload.
JPIODFW_ProductsModel::$mode = 'unavailable';
$GLOBALS['remote_error'] = false;
$GLOBALS['remote_code'] = 200;
$GLOBALS['remote_body'] = json_encode([
    'isSuccess' => true,
    'objects' => [['id' => 77, 'name' => 'CanaryCategoryNameMustNotLeak']],
], JSON_UNESCAPED_UNICODE);
$GLOBALS['token_fixture'] = 'diag-canary-token-value';
$GLOBALS['transients'] = [];
$out = F::filter(['category' => ['77']]);
ck($out === ['category' => ['CanaryCategoryNameMustNotLeak']], 'diag canary resolution maps');
$diag = $GLOBALS['transients'][F::DIAG_TRANSIENT] ?? null;
ck(is_array($diag), 'diag transient written after resolution');
$allowed = ['probe_outcome', 'remote_outcome', 'entries', 'entries_count', 'probe_entries', 'remote_entries', 'top_keys', 'entry_keys', 'ts'];
ck(array_diff(array_keys($diag), $allowed) === [], 'diag contains only outcomes/counts/top_keys/entry_keys/ts fields');
ck(($diag['probe_outcome'] ?? null) === 'empty' && ($diag['remote_outcome'] ?? null) === 'map', 'diag outcome enums after resolution');
ck(($diag['entries'] ?? null) === 1 && ($diag['entries_count'] ?? null) === 1
    && ($diag['probe_entries'] ?? null) === 0 && ($diag['remote_entries'] ?? null) === 1, 'diag entry counts after resolution');
ck(in_array('objects', $diag['top_keys'] ?? [], true) && in_array('isSuccess', $diag['top_keys'] ?? [], true)
    && count($diag['top_keys'] ?? []) <= 10, 'diag top keys are remote JSON key names, capped at 10');
ck(is_int($diag['ts'] ?? null) && ($diag['ts'] ?? 0) >= time() - 5 && ($diag['ts'] ?? PHP_INT_MAX) <= time() + 5, 'diag ts is current unix time');
$diagJson = json_encode($diag);
ck(!str_contains($diagJson, 'diag-canary-token-value'), 'canary token never in diag payload');
ck(!str_contains($diagJson, 'CanaryCategoryNameMustNotLeak'), 'canary category name never in diag payload');
$diagTtl = null;
foreach ($GLOBALS['transient_sets'] as $set) {
    if (($set[0] ?? null) === F::DIAG_TRANSIENT) {
        $diagTtl = $set[2] ?? null;
    }
}
ck($diagTtl === 3600, 'diag transient TTL is 3600');
$GLOBALS['token_fixture'] = 'fixture-token-canary';

// --- Diag entry_keys: first-entry KEY NAMES only, never values. ---
// Remote path with exotic (parser-accepted) entry keys: the map still
// resolves via id_category + nombre, diag carries exactly the first
// entry's key names, and neither the canary name value nor the canary
// token value ever appears in the diag payload.
JPIODFW_ProductsModel::$mode = 'unavailable';
$GLOBALS['remote_error'] = false;
$GLOBALS['remote_code'] = 200;
$GLOBALS['token_fixture'] = 'entry-keys-canary-token-value';
$GLOBALS['remote_body'] = json_encode([
    'isSuccess' => true,
    'objects' => [['id_category' => 5, 'nombre' => 'CanaryNameXYZ', 'cod' => 'x9']],
], JSON_UNESCAPED_UNICODE);
$GLOBALS['transients'] = [];
$out = F::filter(['category' => ['5']]);
ck($out === ['category' => ['CanaryNameXYZ']], 'entry_keys remote exotic keys still map via parser');
$diag = $GLOBALS['transients'][F::DIAG_TRANSIENT] ?? null;
ck(is_array($diag) && ($diag['entry_keys'] ?? null) === ['id_category', 'nombre', 'cod'], 'remote diag entry_keys are exactly first-entry key names');
$diagJson = json_encode($diag);
ck(!str_contains($diagJson, 'CanaryNameXYZ'), 'remote diag never contains canary name value');
ck(!str_contains($diagJson, 'entry-keys-canary-token-value'), 'remote diag never contains canary token value');
$GLOBALS['token_fixture'] = 'fixture-token-canary';

// Garbage/empty remote bodies and scalar entries: no entry keys, no
// map, payload unchanged (fail-visible) and nothing cached as a map.
foreach ([
    'empty-object' => '{}',
    'empty-list' => '[]',
    'scalar-entries' => json_encode(['objects' => ['Hogar', 'Cocina']], JSON_UNESCAPED_UNICODE),
] as $label => $body) {
    JPIODFW_ProductsModel::$mode = 'unavailable';
    $GLOBALS['remote_error'] = false;
    $GLOBALS['remote_code'] = 200;
    $GLOBALS['remote_body'] = $body;
    $GLOBALS['transients'] = [];
    $out = F::filter(['category' => ['1248']]);
    ck($out === ['category' => ['1248']], "entry_keys garbage ({$label}) fail-visible unchanged");
    $diag = $GLOBALS['transients'][F::DIAG_TRANSIENT] ?? null;
    ck(is_array($diag) && ($diag['entry_keys'] ?? null) === [], "entry_keys garbage ({$label}) empty in diag");
    ck(!isset($GLOBALS['transients'][F::TRANSIENT]), "entry_keys garbage ({$label}) failure not cached as map");
}

// Over-long (>64-char) entry key name: skipped in diag, while the
// normal keys of the same entry are kept and the entry still maps.
$overLongKey = str_repeat('k', 65);
JPIODFW_ProductsModel::$mode = 'unavailable';
$GLOBALS['remote_error'] = false;
$GLOBALS['remote_code'] = 200;
$GLOBALS['remote_body'] = json_encode([
    'objects' => [[$overLongKey => 'dropped-value', 'id' => 66, 'name' => 'OverLongKeySibling']],
], JSON_UNESCAPED_UNICODE);
$GLOBALS['transients'] = [];
$out = F::filter(['category' => ['66']]);
ck($out === ['category' => ['OverLongKeySibling']], 'over-long entry key sibling still maps');
$diag = $GLOBALS['transients'][F::DIAG_TRANSIENT] ?? null;
ck(is_array($diag) && ($diag['entry_keys'] ?? null) === ['id', 'name'], 'over-long entry key skipped, normal keys present in diag');
ck(!str_contains(json_encode($diag), $overLongKey), 'over-long entry key name not in diag payload');

// --- categoryMapForPayload(): HTTP-layer seam over categoryMap(). ---
// Transient hit: cached map returned with no provider call and no
// further transient writes (remote would fail if consulted).
JPIODFW_ProductsModel::$mode = 'unavailable';
$GLOBALS['remote_error'] = true;
$GLOBALS['transients'] = [F::TRANSIENT => ['1248' => 'Ropa Deportiva', '1247' => 'Bisutería']];
$callsBefore = count($GLOBALS['remote_calls']);
$setsBefore = count($GLOBALS['transient_sets']);
ck(F::categoryMapForPayload() === ['1248' => 'Ropa Deportiva', '1247' => 'Bisutería']
    && count($GLOBALS['remote_calls']) === $callsBefore
    && count($GLOBALS['transient_sets']) === $setsBefore,
    'categoryMapForPayload transient hit returns cached map without provider calls');

// Cache miss: resolves through probe+remote union, writes diag, caches.
$GLOBALS['remote_error'] = false;
$GLOBALS['remote_code'] = 200;
$GLOBALS['remote_body'] = json_encode([
    'isSuccess' => true,
    'objects' => [['id' => 88, 'name' => 'PayloadMapCategory']],
], JSON_UNESCAPED_UNICODE);
$GLOBALS['token_fixture'] = 'payload-seam-canary-token';
$GLOBALS['transients'] = [];
$callsBefore = count($GLOBALS['remote_calls']);
$setsBefore = count($GLOBALS['transient_sets']);
ck(F::categoryMapForPayload() === ['88' => 'PayloadMapCategory']
    && count($GLOBALS['remote_calls']) === $callsBefore + 1,
    'categoryMapForPayload miss resolves via provider');
ck(($GLOBALS['transients'][F::TRANSIENT] ?? null) === ['88' => 'PayloadMapCategory']
    && count($GLOBALS['transient_sets']) === $setsBefore + 2,
    'categoryMapForPayload miss caches map and writes diag');
$diag = $GLOBALS['transients'][F::DIAG_TRANSIENT] ?? null;
ck(is_array($diag)
    && ($diag['remote_outcome'] ?? null) === 'map'
    && ($diag['entries_count'] ?? null) === 1
    && !str_contains(json_encode($diag), 'PayloadMapCategory')
    && !str_contains(json_encode($diag), 'payload-seam-canary-token'),
    'categoryMapForPayload miss diag sanitized, no names or tokens');
$GLOBALS['token_fixture'] = 'fixture-token-canary';

// Cache miss with both sources failing: null safely, no map cached.
JPIODFW_ProductsModel::$mode = 'unavailable';
$GLOBALS['remote_error'] = true;
$GLOBALS['transients'] = [];
ck(F::categoryMapForPayload() === null && !isset($GLOBALS['transients'][F::TRANSIENT]),
    'categoryMapForPayload miss failure returns null safely, never cached as map');
$GLOBALS['remote_error'] = false;

echo json_encode(['status' => 'PASS', 'cases' => $cases]) . PHP_EOL;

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
// JPIODFW_ProductsModel is intentionally absent here: the vendor-probe
// path must no-op and the remote categories read must take over.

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
ck(count($GLOBALS['transient_sets']) === 1, 'map cached once');
[$tKey, $tMap, $tTtl] = $GLOBALS['transient_sets'][0];
ck($tKey === F::TRANSIENT && $tTtl === 3600
    && $tMap === ['1247' => 'Bisutería', '1248' => 'Ropa Deportiva', '1' => 'Hogar'], 'transient key/map/TTL <= 3600');

// Second load: transient hit, no further remote read.
$out = F::filter(['category' => ['1247']]);
ck($out === ['category' => ['Bisutería']] && count($GLOBALS['remote_calls']) === 1, 'transient hit avoids remote read');

// Name filter: unchanged, still no remote read.
$out = F::filter(['category' => ['Bisutería']]);
ck($out === ['category' => ['Bisutería']] && count($GLOBALS['remote_calls']) === 1, 'name passthrough via subscriber');

// Remote failure: payload unchanged, failure never cached.
$GLOBALS['transients'] = [];
$GLOBALS['remote_error'] = true;
$setsBefore = count($GLOBALS['transient_sets']);
$callsBefore = count($GLOBALS['remote_calls']);
$out = F::filter(['category' => ['1248']]);
ck($out === ['category' => ['1248']], 'transport failure fail-visible');
$out = F::filter(['category' => ['1248']]);
ck(count($GLOBALS['remote_calls']) === $callsBefore + 2
    && count($GLOBALS['transient_sets']) === $setsBefore, 'failures not cached');

// Non-200 response: unchanged.
$GLOBALS['remote_error'] = false;
$GLOBALS['remote_code'] = 401;
$GLOBALS['remote_body'] = '';
ck(F::filter(['category' => ['1248']]) === ['category' => ['1248']], 'HTTP 401 unchanged');
$GLOBALS['remote_code'] = 200;

// Non-array payload passes through untouched.
ck(F::filter('raw') === 'raw' && F::filter(null) === null, 'non-array payload passthrough');

// categoryMap() with injected fetcher: caches success, never failure.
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

echo json_encode(['status' => 'PASS', 'cases' => $cases]) . PHP_EOL;

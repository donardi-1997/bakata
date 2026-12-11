<?php
declare(strict_types=1);
// Isolated executable contract: no WordPress bootstrap, network or credentials.
define('ABSPATH', __DIR__);
define('MINUTE_IN_SECONDS', 60);
$GLOBALS['options'] = [
    '_mp_access_token_test' => 'TEST-' . str_repeat('a', 24),
    '_mp_access_token_prod' => '',
    '_mp_client_id' => 'fixture-app',
    '_test_user_v1' => true,
    'checkbox_checkout_test_mode' => 'yes',
];
$GLOBALS['transients'] = [];
function get_option($key, $default = false) { return $GLOBALS['options'][$key] ?? $default; }
function get_transient($key) { return $GLOBALS['transients'][$key] ?? false; }
function set_transient($key, $value, $ttl) { $GLOBALS['transients'][$key] = $value; return true; }
function delete_transient($key) { unset($GLOBALS['transients'][$key]); return true; }
function home_url($path) { return 'http://localhost:8091/'; }
function wp_parse_url($url) { return parse_url($url); }
function wp_salt($scheme) { return 'offline-fixture-salt'; }
function add_filter(...$args) {}
function add_action(...$args) {}
require __DIR__ . '/../infra/mp-sandbox/mu-plugins/mp-sandbox-guard.php';
putenv('BAKATA_MP_EXPECTED_SELLER_ID=123');
$cases = 0;
function check(bool $condition, string $label): void {
    $GLOBALS['cases']++;
    if (!$condition) { throw new RuntimeException($label); }
}
function proof(int $expires): void {
    set_transient(BAKATA_MP_SANDBOX_SELLER_PROOF, [
        'binding' => bakata_mp_sandbox_proof_binding(), 'expires_at' => $expires,
    ], 900);
}
function http_args(string $method): array {
    return [
        'method' => $method, 'redirection' => 0, 'sslverify' => true,
        'reject_unsafe_urls' => true,
        'headers' => ['Authorization' => 'Bearer ' . get_option('_mp_access_token_test')],
    ];
}
$api = 'https://api.mercadopago.com';
$valid = ['id' => '123', 'site_id' => 'MCO', 'tags' => ['test_user']];
check(bakata_mp_sandbox_configured(), 'local configuration');
check(!bakata_mp_sandbox_ready(), 'local flag is insufficient');
check(bakata_mp_sandbox_http_allowed(http_args('GET'), $api . '/users/me'), 'verification permitted before proof');
check(!bakata_mp_sandbox_http_allowed(http_args('POST'), $api . '/v1/asgard/preferences'), 'payment blocked before proof');
check(bakata_mp_sandbox_seller_valid($valid), 'canonical identity');
foreach ([
    ['id' => '124'], ['site_id' => 'MLA'], ['tags' => []], ['id' => '0'],
] as $mutation) {
    check(!bakata_mp_sandbox_seller_valid($mutation + $valid), 'invalid seller');
}
proof(time() + 60);
check(bakata_mp_sandbox_ready(), 'valid proof');
check(bakata_mp_sandbox_http_allowed(http_args('POST'), $api . '/v1/asgard/preferences'), 'payment admitted after proof');
$GLOBALS['options']['_mp_access_token_test'] = 'TEST-' . str_repeat('b', 24);
check(!bakata_mp_sandbox_ready(), 'token rotation invalidates proof');
proof(time() + 60);
$GLOBALS['options']['_mp_client_id'] = 'other-app';
check(!bakata_mp_sandbox_ready(), 'application change invalidates proof');
proof(time() + 60);
putenv('BAKATA_MP_EXPECTED_SELLER_ID=124');
check(!bakata_mp_sandbox_ready(), 'expected seller change invalidates proof');
proof(time() - 1);
check(!bakata_mp_sandbox_ready(), 'expired proof');
proof(time() + 60);
$GLOBALS['options']['_mp_access_token_prod'] = get_option('_mp_access_token_test');
check(!bakata_mp_sandbox_ready(), 'collision blocks proof');
$GLOBALS['options']['_mp_access_token_prod'] = '';
check(bakata_mp_sandbox_http_allowed(http_args('POST'), $api . '/ppcore/prod/configurations-api/onboarding/v1/integration'), 'native linking permitted');
check(!bakata_mp_sandbox_ready(), 'new linking invalidates proof');
echo json_encode(['ok' => true, 'cases' => $cases]), PHP_EOL;

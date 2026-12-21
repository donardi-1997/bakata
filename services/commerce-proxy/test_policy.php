<?php
declare(strict_types=1);
require dirname(__DIR__, 2) . '/wp-content/plugins/bakata-core/src/Commerce/CatalogProxy.php';
use Bakata\Core\Commerce\CatalogProxy;

// Each entry groups URLs that share one policy rule. Reviewed Dropi catalog
// reads are allowed; mutations, unreviewed reads, queries, scheme/port,
// authority changes and unrelated hosts are denied. Mercado Pago allows the
// Checkout Pro creation, the reconciling reads and the single validated
// credentials parameter; refunds and account mutations stay denied.
$cases = [
    [[
        'https://api.dropi.co/integrations/products/v2/1',
        'https://api.dropi.co/integrations/products/v2/99',
        'https://api.dropi.co/integrations/products/v2/999999999999',
        'https://api.dropi.co/integrations/categories/',
        'https://api.dropi.co:443/integrations/categories/',
    ], 'GET', true],
    [['https://api.dropi.co/integrations/products/index'], 'POST', true],
    [[
        'https://api.dropi.co/integrations/products/v2/99',
        'https://api.dropi.co/integrations/products/99',
        'https://api.dropi.co/integrations/orders/myorders',
    ], 'POST', false],
    [['https://api.dropi.co/integrations/importlist/importstore/1'], 'PUT', false],
    // Bodegas remains denied: no existing code validates that endpoint's
    // response, so the reviewed flow is not justified yet.
    [['https://api.dropi.co/integrations/warehouses/'], 'GET', false],
    [[
        'https://api.dropi.co/integrations/products/v2/0',
        'https://api.dropi.co/integrations/products/v2/1234567890123',
        'https://api.dropi.co/integrations/products/v2/99/extra',
        'https://api.dropi.co/integrations/products/v2/99?x=1',
        'https://api.dropi.co/integrations/products/v2/99/',
        'https://api.dropi.co/integrations/products/v2/%39',
    ], 'GET', false],
    [[
        'https://api.dropi.co/integrations/categories/?redirect=1',
        'https://api.dropi.co/integrations/categories/#section',
        'http://api.dropi.co/integrations/categories/',
        'https://api.dropi.co:8443/integrations/categories/',
        'https://user@api.dropi.co/integrations/categories/',
        'https://API.DROPI.CO/integrations/categories/',
        'https://api.dropi.co./integrations/categories/',
        'https://127.0.0.1/integrations/categories/',
        'https://api.dropi.co.evil.invalid/integrations/categories/',
        'https:/api.dropi.co/integrations/categories/',
        'https://api.dropi.co:99999/integrations/categories/',
        "https://api.dropi.co/integrations/categories/\r\nX: y",
        'https://api．dropi.co/integrations/categories/',
        'https://ＡＰＩ．ＤＲＯＰＩ．ＣＯ/integrations/categories/',
        "https://api\u{2024}dropi\u{2024}co/integrations/categories/",
        "https://api\u{FE52}dropi\u{FE52}co/integrations/categories/",
        'https://api%2edropi.co/integrations/categories/',
        'https://api%09.dropi.co/integrations/categories/',
        'https:\\api.dropi.co/integrations/categories/',
        'https:// api.dropi.co/integrations/categories/',
        'https://api.dropi.co:443:443/integrations/categories/',
    ], 'GET', false],
    [[
        'https://api.dropi.co/integrations/products/index?x=1',
        'https://api.dropi.co/integrations/products/index?',
    ], 'POST', false],
    [['https://api.mercadopago.com/users/me', 'https://api.mercadopago.com:443/users/me',
       'https://api.mercadopago.com/sites/MCO/payment_methods',
       'https://api.mercadopago.com/v1/asgard/payment-methods',
       'https://api.mercadopago.com/applications/1234567890123456',
       'https://api.mercadopago.com/plugins-credentials-wrapper/credentials',
       'https://api.mercadopago.com/v1/payments/123',
       'https://api.mercadopago.com/v1/payments/123456789012345678',
       'https://api.mercadopago.com/merchant_orders/123',
       'https://api.mercadopago.com/merchant_orders/search?preference_id=123456789-abcdef12-3456'],
      'GET', true],
    [['https://api.mercadopago.com/checkout/preferences',
       'https://api.mercadopago.com/v1/asgard/preferences'], 'POST', true],
    [[
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=APP_USR-abcdefgh',
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=TEST-abc_123-XYZ',
    ], 'GET', true],
    [[
        'https://api.mercadopago.com/v1/payment_methods',
        'https://api.mercadopago.com/applications/',
        'https://api.mercadopago.com/applications/abc',
        'https://api.mercadopago.com/applications/0123',
        'https://api.mercadopago.com/applications/123?x=1',
        'https://api.mercadopago.com/v1/asgard/payment-methods?x=1',
        'https://api.mercadopago.com/sites/mco/payment_methods',
        'https://api.mercadopago.com/sites/MCOX/payment_methods',
        'https://api.mercadopago.com/sites/MCO/payment_methods?x=1',
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?x=1',
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=APP_USR-x',
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=APP_USR-abcdefgh&extra=1',
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?x=1&public_key=APP_USR-abcdefgh',
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=APP_USR-abc%2Fdef',
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=',
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=APP_USR-abcdefgh#fragment',
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=app_usr-abcdefgh',
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=APP_USR-abcdefgh&public_key=APP_USR-abcdefgh',
    ], 'GET', false],
    [[
        'https://api.mercadopago.com/v1/payments',
        'https://api.mercadopago.com/v1/payments/123',
        'https://api.mercadopago.com/users/me',
        'https://api.mercadopago.com/merchant_orders/123',
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials?public_key=APP_USR-abcdefgh',
    ], 'POST', false],
    [[
        'https://api.mercadopago.com/users/me',
        'https://api.mercadopago.com/v1/payments/123',
    ], 'PUT', false],
    [[
        'https://api.mercadopago.com/',
        'https://api.mercadopago.com/users/me/',
        'https://api.mercadopago.com/users/me?x=1',
        'https://api.mercadopago.com/plugins-credentials-wrapper/credentials/',
        'https://api.mercadopago.com/v1/payments',
        'https://api.mercadopago.com/v1/payments/abc',
        'https://api.mercadopago.com/v1/payments/123?x=1',
        'https://api.mercadopago.com/v1/payments/0123',
        'https://api.mercadopago.com/merchant_orders/search',
        'https://api.mercadopago.com/merchant_orders/search?x=1',
        'https://api.mercadopago.com/merchant_orders/search?preference_id=',
        'https://api.mercadopago.com/merchant_orders/search?preference_id=a&preference_id=b',
        'https://api.mercadopago.com/checkout/preferences',
        'http://api.mercadopago.com/users/me',
        'https://api.mercadopago.com:8443/users/me',
        'https://user@api.mercadopago.com/users/me',
        'https://api.mercadopago.com./users/me',
        'https://api.mercadopago.com.evil.invalid/users/me',
    ], 'GET', false],
];
foreach ($cases as [$urls, $method, $expected]) {
    foreach ((array) $urls as $url) {
        if (CatalogProxy::allowed($url, $method) !== $expected) {
            throw new RuntimeException('Catalog policy mismatch: ' . $method . ' ' . $url);
        }
    }
}
// Method spelling: lowercase is normalized, but trailing whitespace, CRLF and
// verbs outside the reviewed reads are never accepted.
foreach ([
    ['https://api.dropi.co/integrations/categories/', 'get', true],
    ['https://api.dropi.co/integrations/categories/', 'Get', true],
    ['https://api.dropi.co/integrations/products/index', 'post', true],
    ['https://api.dropi.co/integrations/categories/', 'GET ', false],
    ["https://api.dropi.co/integrations/categories/", "GET\r\n", false],
    ['https://api.dropi.co/integrations/categories/', 'HEAD', false],
    ['https://api.dropi.co/integrations/categories/', 'DELETE', false],
    ['https://api.dropi.co/integrations/categories/', 'PATCH', false],
] as [$url, $method, $expected]) {
    if (CatalogProxy::allowed($url, $method) !== $expected) {
        throw new RuntimeException('Catalog method mismatch: ' . json_encode($method));
    }
}
// Standalone offline harness: any capability check here would mean the
// earlier HTTP decision was not honored before attempting transport.
class WP_Error {
    public function __construct(public string $code, public string $message = '') {}
}
function current_user_can(string $capability): bool {
    throw new RuntimeException('Earlier HTTP decision must prevent capability/transport checks');
}
$prior = new WP_Error('prior_guard_denied', 'Denied by an earlier guard.');
$decisionCases = 0;
foreach ([
    ['GET', 'https://api.dropi.co/integrations/categories/'],
    ['GET', 'https://api.mercadopago.com/users/me'],
] as [$method, $url]) {
    if (CatalogProxy::request($prior, ['method' => $method], $url) !== $prior) {
        throw new RuntimeException('Earlier denial was not preserved');
    }
    ++$decisionCases;
    $result = CatalogProxy::request(['response' => ['code' => 200]], ['method' => $method], $url);
    if (!$result instanceof WP_Error || $result->code !== 'commerce_proxy_denied') {
        throw new RuntimeException('Preempted success bypassed provider policy');
    }
    ++$decisionCases;
}
if (CatalogProxy::request($prior, [], 'https://example.invalid/') !== $prior) {
    throw new RuntimeException('Unrelated provider decision changed');
}
++$decisionCases;
// Mercado Pago request headers: the plugin's context headers pass, anything
// else (cookies, forwarding, host overrides) is refused. Dropi keeps its own list.
$headerRule = new ReflectionMethod(CatalogProxy::class, 'requestHeaders');
$headerRule->setAccessible(true);
$mpAllowed = ['Authorization' => 'Bearer x', 'Content-Type' => 'application/json',
    'x-platform-id' => 'BP1EF6QIC4P001KBGQ10', 'x-product-id' => 'BT2', 'x-integrator-id' => 'dev_1', 'Accept' => 'application/json'];
if ($headerRule->invoke(null, $mpAllowed, 'mercadopago') === null) {
    throw new RuntimeException('Mercado Pago context headers were refused');
}
foreach (['Cookie', 'X-Forwarded-For', 'Host', 'x-device-fingerprint'] as $name) {
    if ($headerRule->invoke(null, [$name => 'v'], 'mercadopago') !== null) {
        throw new RuntimeException('Mercado Pago accepted an unreviewed header: ' . $name);
    }
}
if ($headerRule->invoke(null, ['x-product-id' => 'BT2'], 'dropi') !== null) {
    throw new RuntimeException('Dropi accepted a Mercado Pago header');
}
echo json_encode(['status' => 'PASS', 'policy_cases' => count($cases), 'prior_decision_cases' => $decisionCases]) . "\n";

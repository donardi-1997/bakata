<?php
declare(strict_types=1);
require dirname(__DIR__, 2) . '/wp-content/plugins/bakata-core/src/Commerce/CatalogProxy.php';
use Bakata\Core\Commerce\CatalogProxy;

$cases = [
    ['https://api.dropi.co/integrations/products/index', 'POST', true],
    ['https://api.dropi.co/integrations/products/v2/99', 'GET', true],
    ['https://api.dropi.co/integrations/products/v2/99', 'POST', false],
    ['https://api.dropi.co/integrations/products/v2/99/extra', 'GET', false],
    ['https://api.dropi.co/integrations/products/v2/99?x=1', 'GET', false],
    ['https://api.dropi.co:443/integrations/categories/', 'GET', true],
    ['https://api.dropi.co:8443/integrations/categories/', 'GET', false],
    ['https://user@api.dropi.co/integrations/categories/', 'GET', false],
    ['https://api.dropi.co/integrations/categories/?redirect=1', 'GET', false],
    ['http://api.dropi.co/integrations/categories/', 'GET', false],
    ['https://api.dropi.co/integrations/orders', 'POST', false],
    ['https://api.dropi.co/integrations/importlist/importstore/1', 'POST', false],
    ['https://api.mercadopago.com/', 'GET', false],
    ['https://127.0.0.1/integrations/categories/', 'GET', false],
];
foreach ($cases as [$url, $method, $expected]) {
    if (CatalogProxy::allowed($url, $method) !== $expected) {
        throw new RuntimeException('Catalog policy mismatch');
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
    ['POST', 'https://api.dropi.co/integrations/products/index'],
] as [$method, $url]) {
    if (CatalogProxy::request($prior, ['method' => $method], $url) !== $prior) {
        throw new RuntimeException('Earlier denial was not preserved');
    }
    ++$decisionCases;
    $result = CatalogProxy::request(['response' => ['code' => 200]], ['method' => $method], $url);
    if (!$result instanceof WP_Error || $result->code !== 'commerce_proxy_denied') {
        throw new RuntimeException('Preempted success bypassed catalog policy');
    }
    ++$decisionCases;
}
if (CatalogProxy::request($prior, [], 'https://example.invalid/') !== $prior) {
    throw new RuntimeException('Unrelated provider decision changed');
}
++$decisionCases;
echo json_encode(['status' => 'PASS', 'policy_cases' => count($cases), 'prior_decision_cases' => $decisionCases]) . "\n";

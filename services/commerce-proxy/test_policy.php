<?php
declare(strict_types=1);
require '/candidate/wp-content/plugins/bakata-core/src/Commerce/CatalogProxy.php';
use Bakata\Core\Commerce\CatalogProxy;

$cases = [
    ['https://api.dropi.co/integrations/products/index', 'POST', true],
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
echo json_encode(['status' => 'PASS', 'policy_cases' => count($cases)]) . "\n";

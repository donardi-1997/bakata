<?php
declare(strict_types=1);

/**
 * Offline characterization of MP 8.11.0, not a sandbox payment certification.
 * Usage: php scripts/test-mp-upstream-outage.php /path/to/woocommerce-mercadopago
 * Reads an operator-supplied official distribution; never loads its bootstrap.
 */
define('ABSPATH', __DIR__ . '/');
$root = $argv[1] ?? '';
if (!is_dir($root)) {
    throw new RuntimeException('Supply the extracted MP 8.11.0 distribution.');
}
final class WP_Error
{
    public function get_error_code(): string { return 'http_request_failed'; }
    public function get_error_message(): string { return 'Synthetic offline transport failure'; }
}
function wp_remote_request(string $url, array $args): WP_Error
{
    if (!str_starts_with($url, 'https://api.mercadopago.com/')
        || $args['method'] !== 'GET' || $args['redirection'] !== 0) {
        throw new RuntimeException('Unexpected request contract.');
    }
    return new WP_Error();
}
function is_wp_error(mixed $response): bool { return $response instanceof WP_Error; }

foreach (['Api/Http/HttpClientInterface', 'Api/Http/HttpResponse',
          'Api/Http/TransportException', 'Api/Http/WordPressHttpClient',
          'Helpers/Requester', 'Configs/Seller'] as $file) {
    require $root . '/src/' . $file . '.php';
}
use MercadoPago\Woocommerce\Api\Http\TransportException;
use MercadoPago\Woocommerce\Api\Http\HttpResponse;
use MercadoPago\Woocommerce\Api\Http\WordPressHttpClient;
use MercadoPago\Woocommerce\Configs\Seller;
use MercadoPago\Woocommerce\Helpers\Requester;

// The real HTTP adapter with a WP_Error, even for an allowed host, throws.
$client = new WordPressHttpClient('https://api.mercadopago.com');
try {
    $client->request('GET', '/plugins-credentials-wrapper/credentials?public_key=TEST-offline');
    throw new RuntimeException('Expected upstream transport exception.');
} catch (TransportException) {
    echo "ok: allowed-host transport failure still throws (no network)\n";
}

// Inject only the failing dependency; exercise the real Seller method.
$requester = new class extends Requester {
    public function __construct() {}
    public function get(string $uri, array $headers = []): HttpResponse
    {
        throw new TransportException('http_request_failed', 'Synthetic offline failure');
    }
};
$reflection = new ReflectionClass(Seller::class);
$seller = $reflection->newInstanceWithoutConstructor();
$reflection->getProperty('requester')->setValue($seller, $requester);
try {
    $seller->isExpiredPublicKey('TEST-offline');
    throw new RuntimeException('Expected uncaught Seller transport exception.');
} catch (TransportException) {
    echo "ok: Seller propagates transport exception; allowlist is not outage recovery\n";
}

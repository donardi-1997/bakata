<?php
declare(strict_types=1);

final class WP_Error
{
    public function __construct(private string $code, private string $message, private array $data = []) {}
    public function get_error_code(): string { return $this->code; }
    public function get_error_data(): array { return $this->data; }
}
final class WP_REST_Response
{
    public function __construct(public array $data, public int $status) {}
}
final class WP_REST_Request
{
    public function __construct(private string $body, private array $headers = []) {}
    public function get_body(): string { return $this->body; }
    public function get_header(string $name): ?string { return $this->headers[strtolower($name)] ?? null; }
}

$GLOBALS['bk_test_options'] = [];
$GLOBALS['bk_test_hooks'] = [];
$GLOBALS['bk_test_routes'] = [];
function add_action(string $hook, callable $callback): void {
    $GLOBALS['bk_test_hooks'][$hook][] = $callback;
}
function register_rest_route(string $namespace, string $route, array $args): void {
    $GLOBALS['bk_test_routes'][$namespace.$route] = $args;
}
function get_option(string $key, mixed $default = false): mixed {
    return $GLOBALS['bk_test_options'][$key] ?? $default;
}
function update_option(string $key, mixed $value, mixed $autoload = null): bool {
    $GLOBALS['bk_test_options'][$key] = $value;
    return true;
}

require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CommercialCenterSnapshot.php';
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/CommercialCenterIngest.php';
use Bakata\Core\Intelligence\CommercialCenterIngest as Ingest;
use Bakata\Core\Intelligence\CommercialCenterSnapshot as Snapshot;

function check(bool $ok): void {
    if (!$ok) { throw new RuntimeException('Commercial center signed ingest assertion failed.'); }
}
function requestFor(string $body, string $timestamp, string $secret): WP_REST_Request {
    $message = "bakata-commercial-center-v1\n{$timestamp}\n".hash('sha256', $body);
    return new WP_REST_Request($body, [
        'x-bakata-timestamp' => $timestamp,
        'x-bakata-signature' => 'v1='.hash_hmac('sha256', $message, $secret),
    ]);
}

$raw = stream_get_contents(STDIN, Snapshot::MAX_BYTES + 1);
check(is_string($raw) && Snapshot::decode($raw)['spend_authorized'] === false);
$secret = str_repeat('k', 32);
define('BAKATA_COMMERCIAL_CENTER_HMAC_KEY', $secret);
Ingest::register();
$GLOBALS['bk_test_hooks']['rest_api_init'][0]();
check(($GLOBALS['bk_test_routes']['bakata/v1/commercial-center']['methods'] ?? null) === 'POST');
$timestamp = (string) time();
$request = requestFor($raw, $timestamp, $secret);
check(Ingest::authenticate($request) === true);

$badSignature = new WP_REST_Request($raw, [
    'x-bakata-timestamp' => $timestamp, 'x-bakata-signature' => 'v1='.str_repeat('0', 64),
]);
$result = Ingest::authenticate($badSignature);
check($result instanceof WP_Error && $result->get_error_code() === 'bakata_commercial_center_auth');
$oldTimestamp = requestFor($raw, (string) (time() - 301), $secret);
$result = Ingest::authenticate($oldTimestamp);
check($result instanceof WP_Error);
$original = requestFor($raw, $timestamp, $secret);
$altered = new WP_REST_Request($raw.' ', [
    'x-bakata-timestamp' => $timestamp,
    'x-bakata-signature' => $original->get_header('x-bakata-signature'),
]);
check(Ingest::authenticate($altered) instanceof WP_Error);

$response = Ingest::receive($request);
check($response instanceof WP_REST_Response && $response->status === 200 && $response->data['accepted'] === true);
check(get_option('bakata_commercial_center_snapshot_v1') === $raw);
check(Ingest::snapshot()['review_ref'] === Snapshot::decode($raw)['review_ref']);
$again = Ingest::receive($request);
check($again instanceof WP_REST_Response && get_option('bakata_commercial_center_snapshot_v1') === $raw);

$staleBody = str_replace('"as_of":"2026-11-29"', '"as_of":"2026-11-28"', $raw, $replacements);
check($replacements === 1 && Snapshot::decode($staleBody)['as_of'] < Snapshot::decode($raw)['as_of']);
$stale = Ingest::receive(requestFor($staleBody, $timestamp, $secret));
check($stale instanceof WP_Error && $stale->get_error_code() === 'bakata_commercial_center_stale');
check(get_option('bakata_commercial_center_snapshot_v1') === $raw);

$invalidBody = '{"schema":"invalid"}';
$invalid = Ingest::receive(requestFor($invalidBody, $timestamp, $secret));
check($invalid instanceof WP_Error && $invalid->get_error_code() === 'bakata_commercial_center_invalid');
echo "Commercial center signed ingest checks passed.\n";

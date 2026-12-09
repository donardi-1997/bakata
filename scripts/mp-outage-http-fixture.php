<?php
declare(strict_types=1);
if (getenv('BAKATA_MP_OUTAGE_FIXTURE') !== '1' || PHP_SAPI !== 'cli') {
    exit(1);
}
require '/var/www/html/wp-load.php';
if (home_url() !== 'http://proof.invalid') {
    throw new RuntimeException('Isolated site required.');
}
$path = $argv[1] ?? '';
if (!in_array($path, [
    '/',
    '/wp-admin/admin.php?page=wc-settings&tab=checkout&section=woo-mercado-pago-basic',
    '/wp-admin/admin.php?page=mercadopago-settings',
], true)) {
    throw new RuntimeException('Unexpected fixture path.');
}
$cookie = wp_generate_auth_cookie(1, time() + 120, 'auth');
$logged = wp_generate_auth_cookie(1, time() + 120, 'logged_in');
$context = stream_context_create(['http' => [
    'method' => 'GET', 'timeout' => 40, 'ignore_errors' => true,
    'follow_location' => 0,
    'header' => "Host: proof.invalid\r\nCookie: " . AUTH_COOKIE . '=' . $cookie
        . '; ' . LOGGED_IN_COOKIE . '=' . $logged . "\r\n",
]]);
$body = file_get_contents('http://127.0.0.1' . $path, false, $context);
preg_match('/\s(\d{3})\s/', $http_response_header[0] ?? '', $match);
$location = null;
foreach ($http_response_header ?? [] as $header) {
    if (stripos($header, 'Location:') === 0) {
        $location = parse_url(trim(substr($header, 9)), PHP_URL_PATH);
    }
}
echo json_encode([
    'status' => (int) ($match[1] ?? 0),
    'warning' => is_string($body) && str_contains($body, 'Credential verification temporarily unavailable'),
    'fatal' => is_string($body) && (str_contains($body, 'Fatal error') || str_contains($body, 'critical error')),
    'bytes' => is_string($body) ? strlen($body) : 0,
    'redirect_path' => $location,
], JSON_THROW_ON_ERROR);

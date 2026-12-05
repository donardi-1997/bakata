<?php
declare(strict_types=1);

use Bakata\Core\Payments\MercadoPagoWebhookEnqueueResult as E;
use Bakata\Core\Payments\WpMercadoPagoWebhookWorkQueue;

require_once WP_PLUGIN_DIR . '/bakata-core/src/Payments/MercadoPagoWebhookWorkQueue.php';

if (!defined('WP_CLI') || !WP_CLI || getenv('BAKATA_CI_FIXTURES') !== '1'
    || !in_array(wp_parse_url(home_url(), PHP_URL_HOST), ['localhost', '127.0.0.1'], true)
    || !class_exists(WpMercadoPagoWebhookWorkQueue::class)) {
    throw new RuntimeException('Refusing Mercado Pago webhook queue fixtures outside isolated CI.');
}

$GLOBALS['mp_queue_checks'] = 0;
function mp_queue_check(bool $condition, string $label): void
{
    if (!$condition) {
        throw new RuntimeException('Failed: ' . $label);
    }
    $GLOBALS['mp_queue_checks']++;
}
function mp_queue_reject(callable $callback, string $message): void
{
    try {
        $callback();
    } catch (RuntimeException $error) {
        mp_queue_check(str_contains($error->getMessage(), $message), $message);
        return;
    }
    throw new RuntimeException('Expected rejection: ' . $message);
}

global $wpdb;
$admins = get_users(['role' => 'administrator', 'number' => 1, 'fields' => 'ID']);
if (!$admins) {
    throw new RuntimeException('CI administrator missing.');
}
$previousUser = get_current_user_id();
$scope = 'ci.mp-webhook.' . bin2hex(random_bytes(4));
$now = new DateTimeImmutable('now', new DateTimeZone('UTC'));
$request = 'ci-request-' . bin2hex(random_bytes(8));
$paymentId = '123456789123';

try {
    $queue = new WpMercadoPagoWebhookWorkQueue($wpdb, $scope);
    wp_set_current_user(0);
    mp_queue_reject(fn () => $queue->install(), 'administrator or WP-CLI');
    wp_set_current_user((int) $admins[0]);
    $queue->install();
    $queue->install();

    mp_queue_check($queue->enqueue($paymentId, $request, $now) === E::Queued, 'first signed event queued');
    $secondInstance = new WpMercadoPagoWebhookWorkQueue($wpdb, $scope);
    mp_queue_check(
        $secondInstance->enqueue($paymentId, $request, $now) === E::Duplicate,
        'delivery dedupe survives across queue instances',
    );
    mp_queue_reject(
        fn () => $secondInstance->enqueue('123456789124', $request, $now),
        'identity conflict',
    );

    $firstClaim = $queue->claimDue($now, 5);
    mp_queue_check(count($firstClaim) === 1, 'first worker atomically claims event');
    mp_queue_check($firstClaim[0]->attempt === 1, 'claim increments durable attempt count');
    mp_queue_check($secondInstance->claimDue($now, 5) === [], 'concurrent worker cannot claim live lease');
    $retryAt = $queue->defer($firstClaim[0], $now, 'provider-temporary-error', true);
    mp_queue_check($retryAt === $now->getTimestamp() + 30, 'first retry uses bounded backoff');
    mp_queue_check($queue->claimDue($now->modify('+29 seconds'), 5) === [], 'retry is not early');
    $secondClaim = $secondInstance->claimDue($now->modify('+30 seconds'), 5);
    mp_queue_check(count($secondClaim) === 1 && $secondClaim[0]->attempt === 2, 'retry can be claimed durably');
    mp_queue_check($secondInstance->complete($secondClaim[0], $now->modify('+30 seconds')), 'completed work is committed');
    mp_queue_check($queue->claimDue($now->modify('+10 minutes'), 5) === [], 'completed work is never reprocessed');
    mp_queue_check(
        $queue->enqueue($paymentId, $request, $now) === E::Duplicate,
        'completed delivery remains deduplicated',
    );

    $exhaustRequest = 'ci-exhaust-' . bin2hex(random_bytes(8));
    $queue->enqueue('123456789125', $exhaustRequest, $now);
    $runAt = $now;
    foreach ([30, 120, 600, 1800] as $delay) {
        $claim = $queue->claimDue($runAt, 5);
        mp_queue_check(count($claim) === 1, 'bounded retry attempt claimed');
        $next = $queue->defer($claim[0], $runAt, 'provider-temporary-error', true);
        mp_queue_check($next === $runAt->getTimestamp() + $delay, 'retry delay follows bounded schedule');
        $runAt = $runAt->modify('+' . $delay . ' seconds');
    }
    $lastClaim = $queue->claimDue($runAt, 5);
    mp_queue_check(count($lastClaim) === 1 && $lastClaim[0]->attempt === 5, 'fifth attempt claimed');
    mp_queue_check(
        $queue->defer($lastClaim[0], $runAt, 'provider-temporary-error', true) === 0,
        'retry exhaustion becomes terminal',
    );
    mp_queue_check($queue->claimDue($runAt->modify('+1 day'), 5) === [], 'dead work does not loop indefinitely');

    $table = $wpdb->prefix . 'bakata_mp_work_v1';
    $rows = $wpdb->get_results($wpdb->prepare(
        "SELECT delivery_key, fingerprint, payment_id, state, attempts, last_error_code
         FROM {$table} WHERE delivery_key IN (%s, %s)",
        hash('sha256', json_encode(['bakata-mp-work-key-v1', $scope, $request], JSON_THROW_ON_ERROR)),
        hash('sha256', json_encode(['bakata-mp-work-key-v1', $scope, $exhaustRequest], JSON_THROW_ON_ERROR)),
    ), ARRAY_A);
    mp_queue_check(is_array($rows) && count($rows) === 2, 'two durable fixture rows exist');
    $serialized = json_encode($rows, JSON_THROW_ON_ERROR);
    mp_queue_check(!str_contains($serialized, $request) && !str_contains($serialized, $scope), 'raw request ID and scope are not stored');
    mp_queue_check(!str_contains($serialized, 'fixture-secret'), 'no webhook secret is stored');
    mp_queue_check(
        count(array_filter($rows, static fn (array $row): bool => $row['state'] === 'completed')) === 1,
        'completed state persisted',
    );
    mp_queue_check(
        count(array_filter($rows, static fn (array $row): bool => $row['state'] === 'dead')) === 1,
        'exhausted state persisted for manual review',
    );
} finally {
    wp_set_current_user($previousUser);
}

$checks = $GLOBALS['mp_queue_checks'];
if ($checks !== 29) {
    throw new RuntimeException('Unexpected webhook queue contract count: ' . $checks);
}
echo "Mercado Pago MariaDB durable inbox: {$checks} isolated queue, dedupe, lease, retry and privacy checks passed.\n";

<?php
declare(strict_types=1);

define('ABSPATH', __DIR__ . '/../');
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Payments/PreferenceRecovery.php';

function check(bool $condition, string $message): void
{
    if (!$condition) {
        throw new RuntimeException($message);
    }
}

$woo = ['total' => '59900.00', 'currency' => 'COP'];
$merchant = [
    'id' => '46685857111',
    'preference_id' => '3898725550-ac688d9e-5967-4907-b1d6-f5fc67e699c3',
    'external_reference' => 'WCQA-18',
    'collector' => ['id' => '3898725550'],
    'status' => 'closed',
    'order_status' => 'paid',
    'total_amount' => 59900,
    'payments' => [['id' => '193362899780', 'status' => 'approved']],
];
$payment = [
    'id' => '193362899780',
    'order' => ['id' => '46685857111'],
    'preference_id' => $merchant['preference_id'],
    'application_id' => '6096362535288103',
    'collector_id' => '3898725550',
    'external_reference' => 'WCQA-18',
    'status' => 'approved',
    'transaction_amount' => 59900,
    'currency_id' => 'COP',
    'transaction_amount_refunded' => 0,
];
$args = [
    $woo,
    $merchant,
    $payment,
    $merchant['preference_id'],
    '3898725550',
    'WCQA-18',
    '6096362535288103',
];
check(\Bakata\Core\Payments\PreferenceRecovery::isValidApprovedPayment(...$args), 'valid approved payment rejected');

$mutations = [
    ['payment', 'external_reference', 'WCQA-19'],
    ['payment', 'collector_id', '3898725551'],
    ['payment', 'transaction_amount', 59901],
    ['payment', 'currency_id', 'USD'],
    ['payment', 'status', 'pending'],
    ['payment', 'transaction_amount_refunded', 1],
    ['payment', 'application_id', '6096362535288104'],
    ['merchant', 'preference_id', 'other-preference'],
    ['merchant', 'total_amount', 1],
];
foreach ($mutations as [$target, $key, $value]) {
    $changedWoo = $woo;
    $changedMerchant = $merchant;
    $changedPayment = $payment;
    if ($target === 'payment') {
        $changedPayment[$key] = $value;
    } else {
        $changedMerchant[$key] = $value;
    }
    $changed = [$changedWoo, $changedMerchant, $changedPayment, ...array_slice($args, 3)];
    check(!\Bakata\Core\Payments\PreferenceRecovery::isValidApprovedPayment(...$changed), 'unsafe mutation accepted: ' . $key);
}

$duplicate = $merchant;
$duplicate['payments'][] = ['id' => '193362899781', 'status' => 'approved'];
check(
    !\Bakata\Core\Payments\PreferenceRecovery::isValidApprovedPayment(
        $woo,
        $duplicate,
        $payment,
        $merchant['preference_id'],
        '3898725550',
        'WCQA-18',
        '6096362535288103'
    ),
    'duplicate approved attempt accepted'
);

// Exercise the same public run/schedule boundary with a revoked sandbox gate.
// If the worker slips through, the test traps the first order/provider access.
$fixtureEnvironment = 'staging';
$fixtureSite = 'https://qa.bakata.store';
$fixtureApproved = false;
$fixtureOrderReads = 0;
$fixtureScheduleCalls = 0;
function wp_get_environment_type() { return $GLOBALS['fixtureEnvironment']; }
function get_option($name) { return $name === 'siteurl' ? $GLOBALS['fixtureSite'] : false; }
function bqi_qa_mp_sandbox_enabled() { return $GLOBALS['fixtureApproved']; }
function wc_get_orders($args) { $GLOBALS['fixtureOrderReads']++; throw new RuntimeException('Unexpected order scan'); }
function wp_next_scheduled($hook) { $GLOBALS['fixtureScheduleCalls']++; return false; }
function wp_schedule_event($time, $schedule, $hook) { $GLOBALS['fixtureScheduleCalls']++; }
$mercadopago = new stdClass();
$mercadopago->sellerConfig = new class {
    public function getCredentialsAccessToken() { throw new RuntimeException('Unexpected credential read'); }
    public function isTestUser() { return true; }
};
$mercadopago->hooks = (object) ['order' => new class {
    public function syncOrderStatus($order) { throw new RuntimeException('Unexpected sync'); }
}];
foreach ([
    ['staging', 'https://qa.bakata.store', false],
    ['production', 'https://qa.bakata.store', true],
    ['staging', 'https://other.example.invalid', true],
] as [$fixtureEnvironment, $fixtureSite, $fixtureApproved]) {
    \Bakata\Core\Payments\PreferenceRecovery::schedule();
    \Bakata\Core\Payments\PreferenceRecovery::run();
}
check($fixtureOrderReads === 0 && $fixtureScheduleCalls === 0, 'Recovery must not schedule or read orders with revoked approval or wrong environment.');
$fixtureEnvironment = 'staging';
$fixtureSite = 'https://qa.bakata.store';
$fixtureApproved = true;
\Bakata\Core\Payments\PreferenceRecovery::schedule();
check($fixtureScheduleCalls === 2, 'Explicitly approved QA may schedule native recovery.');
echo 'PASS: approved-payment correlation, negative/deduplication and revoked-approval runtime gates' . PHP_EOL;

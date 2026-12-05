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

echo 'PASS: approved-payment correlation and 10 negative/deduplication cases' . PHP_EOL;

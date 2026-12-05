<?php
declare(strict_types=1);

require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Payments/ReconciliationPolicy.php';

use Bakata\Core\Payments\ReconciliationPolicy;

function check(bool $condition, string $message): void
{
    if (!$condition) {
        throw new RuntimeException($message);
    }
}

function policy(string $environment = 'qa', string $mode = 'sandbox'): ReconciliationPolicy
{
    return ReconciliationPolicy::fromConfig([
        'environment' => $environment,
        'mode' => $mode,
        'seller_id' => $environment === 'production' ? 'live-seller-fixture' : 'sandbox-seller-fixture',
        'seller_is_test' => $environment !== 'production',
        'reference_prefix' => $environment === 'production' ? 'WC' : 'WCQA',
        'max_attempts' => 3,
    ]);
}

function input(array $changes = []): array
{
    return [
        'order' => [
            'id' => 24,
            'reference' => 'WCQA-24',
            'amount_minor' => 99900,
            'currency' => 'COP',
            'status' => 'pending',
            'paid' => false,
        ],
        'payment' => [
            'event_id' => '2401',
            'seller_id' => 'sandbox-seller-fixture',
            'seller_is_test' => true,
            'reference' => 'WCQA-24',
            'amount_minor' => 99900,
            'currency' => 'COP',
            'status' => 'approved',
        ],
        'controls' => [
            'signature_verified' => true,
            'lease_acquired' => true,
            'receipt_state' => 'absent',
            'attempt' => 1,
            'transport' => 'ok',
        ],
    ] + $changes;
}

$good = input();
$decision = policy()->evaluate($good['order'], $good['payment'], $good['controls']);
check($decision['native_reconciliation_eligible'], 'Matching approved payment should be eligible for native reconciliation.');
check($decision['status'] === 'eligible-for-native-woocommerce-reconciliation', 'Unexpected accepted status.');

$case = input();
$case['payment']['seller_id'] = 'different-seller-fixture';
check(policy()->evaluate($case['order'], $case['payment'], $case['controls'])['reason_code'] === 'seller-identity-mismatch', 'Seller mismatch must block.');

$case = input();
$case['payment']['amount_minor']++;
check(policy()->evaluate($case['order'], $case['payment'], $case['controls'])['reason_code'] === 'amount-mismatch', 'Amount mismatch must block.');

$case = input();
$case['payment']['currency'] = 'USD';
check(policy()->evaluate($case['order'], $case['payment'], $case['controls'])['reason_code'] === 'currency-mismatch', 'Currency mismatch must block.');

$case = input();
$case['payment']['reference'] = 'WCQA-25';
check(policy()->evaluate($case['order'], $case['payment'], $case['controls'])['reason_code'] === 'reference-mismatch', 'Reference mismatch must block.');

$case = input();
$case['controls']['signature_verified'] = false;
check(policy()->evaluate($case['order'], $case['payment'], $case['controls'])['reason_code'] === 'provider-authentication-failed', 'Unauthenticated provider data must block.');

$case = input();
$case['controls']['lease_acquired'] = false;
check(policy()->evaluate($case['order'], $case['payment'], $case['controls'])['status'] === 'retry', 'Concurrent lease must not execute a second reconciliation.');

$case = input();
$case['controls']['receipt_state'] = 'matching';
check(policy()->evaluate($case['order'], $case['payment'], $case['controls'])['status'] === 'duplicate', 'Matching receipt must be idempotent.');

$case = input();
$case['controls']['receipt_state'] = 'conflict';
check(policy()->evaluate($case['order'], $case['payment'], $case['controls'])['alert_code'] === 'payment-receipt-conflict', 'Conflicting receipt must alert.');

$case = input();
$case['payment']['status'] = 'in_process';
check(policy()->evaluate($case['order'], $case['payment'], $case['controls'])['status'] === 'defer', 'Non-approved payment must not reconcile.');

$case = input();
$case['controls']['transport'] = 'timeout';
$case['controls']['attempt'] = 2;
$retry = policy()->evaluate($case['order'], $case['payment'], $case['controls']);
check($retry['retryable'] && $retry['status'] === 'retry', 'Transient reads may retry within the bounded attempt count.');
$case['controls']['attempt'] = 3;
$stopped = policy()->evaluate($case['order'], $case['payment'], $case['controls']);
check(!$stopped['retryable'] && $stopped['alert_code'] === 'payment-provider-unavailable', 'Retries must stop at the configured maximum.');

$case = input();
$case['controls']['transport'] = 'ambiguous';
$ambiguous = policy()->evaluate($case['order'], $case['payment'], $case['controls']);
check(!$ambiguous['retryable'] && $ambiguous['alert_code'] === 'payment-reconciliation-uncertain', 'Ambiguous outcomes must not replay.');

$case = input();
$case['order']['paid'] = true;
check(!policy()->evaluate($case['order'], $case['payment'], $case['controls'])['native_reconciliation_eligible'], 'Already-paid order must be a no-op.');

try {
    policy('production', 'sandbox');
    throw new RuntimeException('Production accepted sandbox mode.');
} catch (InvalidArgumentException) {
}
try {
    ReconciliationPolicy::fromConfig([
        'environment' => 'production',
        'mode' => 'live',
        'seller_id' => 'live-seller-fixture',
        'seller_is_test' => true,
        'reference_prefix' => 'WC',
        'max_attempts' => 3,
    ]);
    throw new RuntimeException('Production accepted a test seller identity.');
} catch (InvalidArgumentException) {
}
try {
    policy('production', 'live');
    $prod = [
        'order' => ['id' => 24, 'reference' => 'WC-24', 'amount_minor' => 99900, 'currency' => 'COP', 'status' => 'pending', 'paid' => false],
        'payment' => ['event_id' => '2402', 'seller_id' => 'live-seller-fixture', 'seller_is_test' => false, 'reference' => 'WC-24', 'amount_minor' => 99900, 'currency' => 'COP', 'status' => 'approved'],
        'controls' => ['signature_verified' => true, 'lease_acquired' => true, 'receipt_state' => 'absent', 'attempt' => 1, 'transport' => 'ok'],
    ];
    $prodPolicy = policy('production', 'live');
    $prodDecision = $prodPolicy->evaluate($prod['order'], $prod['payment'], $prod['controls']);
    check($prodDecision['native_reconciliation_eligible'], 'Environment-bound production fixture should be eligible.');
    $prod['payment']['event_id'] = '2401';
    $sameProviderEvent = $prodPolicy->evaluate($prod['order'], $prod['payment'], $prod['controls']);
    check(
        $sameProviderEvent['log']['correlation_id'] !== $decision['log']['correlation_id'],
        'Correlation identifiers must be scoped to environment, mode and seller.'
    );
} catch (Throwable $error) {
    throw $error;
}

$safe = $decision['log'];
check(!isset($safe['seller_id'], $safe['event_id'], $safe['token'], $safe['email'], $safe['raw_body']), 'Logs must omit identities, secrets and raw payloads.');
check($safe['event_id_sha256'] === hash('sha256', '2401'), 'Logs should retain only a one-way event reference digest.');
check(
    $safe['correlation_id'] === hash(
        'sha256',
        "bakata-payment-reconciliation-v1\nqa\nsandbox\nsandbox-seller-fixture\n2401"
    ),
    'Correlation ID must be deterministic for a provider event within its environment and seller.'
);
$invalidEvent = input();
$invalidEvent['payment']['event_id'] = 'not-an-id';
check(
    policy()->evaluate($invalidEvent['order'], $invalidEvent['payment'], $invalidEvent['controls'])['log']['correlation_id'] === null,
    'Invalid provider event IDs must not become correlation keys.'
);
check(
    !str_contains(json_encode($safe, JSON_THROW_ON_ERROR), 'sandbox-seller-fixture'),
    'Correlation telemetry must not disclose the configured seller identity.'
);
echo "BPR reconciliation policy tests passed: environment-bound correlation, seller/amount/currency/reference, auth, lease, dedup, retries, ambiguity, state and sanitized logs.\n";

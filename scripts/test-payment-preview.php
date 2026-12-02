<?php
declare(strict_types=1);

use Bakata\Core\Payments\PaymentPreview;
use Bakata\Core\Payments\PaymentPreviewEvent as E;
use Bakata\Core\Payments\PaymentPreviewStatus as S;
use Bakata\Core\Payments\PaymentReceipt as R;

require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Payments/PaymentPreview.php';

$checks = 0;
function paymentCheck(bool $condition, string $label): void {
    global $checks;
    if (!$condition) { throw new RuntimeException('Failed: ' . $label); }
    $checks++;
}
function paymentRejects(callable $fn, string $message): void {
    try { $fn(); } catch (InvalidArgumentException | RuntimeException $e) {
        paymentCheck(str_contains($e->getMessage(), $message), $message);
        return;
    }
    throw new RuntimeException('Expected rejection: ' . $message);
}
$now = new DateTimeImmutable('2026-01-01T00:00:10Z');
$event = static fn(string $id, string $status, string $time, int $refund = 0, string $ref = 'order-fixture-1', int $amount = 123456, string $currency = 'COP'): E =>
    new E($id, $ref, $amount, $currency, $status, $time, $refund);

$payment = new PaymentPreview('order-fixture-1', 123456);
paymentCheck($payment->status() === S::Pending, 'initial state pending');
paymentCheck($payment->apply($event('evt-pending', 'pending', '2026-01-01T00:00:01Z'), $now) === R::Applied, 'pending receipt');
paymentCheck($payment->status() === S::Pending, 'pending stays unpaid');
paymentCheck($payment->apply($event('evt-approve', 'approved', '2026-01-01T00:00:02Z'), $now) === R::Applied, 'approved receipt');
paymentCheck($payment->status() === S::Approved, 'approved state');
paymentCheck($payment->apply($event('evt-approve', 'approved', '2026-01-01T00:00:02Z'), $now) === R::Duplicate, 'identical replay deduped');
paymentRejects(fn() => $payment->apply($event('evt-approve', 'rejected', '2026-01-01T00:00:02Z'), $now), 'identity conflict');
paymentCheck($payment->status() === S::Approved, 'conflicting replay leaves state unchanged');
paymentRejects(fn() => $payment->apply($event('evt-regress', 'pending', '2026-01-01T00:00:03Z'), $now), 'cannot regress');
paymentCheck($payment->apply($event('evt-late', 'pending', '2026-01-01T00:00:01Z'), $now) === R::Stale, 'out of order event classified stale');
paymentCheck($payment->status() === S::Approved, 'stale event cannot regress state');
paymentCheck($payment->apply($event('evt-partial', 'refund', '2026-01-01T00:00:03Z', 40000), $now) === R::Applied, 'partial refund receipt');
paymentCheck($payment->status() === S::PartiallyRefunded && $payment->refundedMinor() === 40000, 'partial refund state');
paymentRejects(fn() => $payment->apply($event('evt-refund-backwards', 'refund', '2026-01-01T00:00:03Z', 30000), $now), 'Refund conflicts');
paymentCheck($payment->apply($event('evt-full', 'refund', '2026-01-01T00:00:04Z', 123456), $now) === R::Applied, 'full refund receipt');
paymentCheck($payment->status() === S::Refunded && $payment->refundedMinor() === 123456, 'full refund state');
paymentRejects(fn() => $payment->apply($event('evt-cancel', 'cancelled', '2026-01-01T00:00:05Z'), $now), 'terminal event conflicts');
paymentRejects(fn() => $payment->apply($event('evt-over', 'refund', '2026-01-01T00:00:05Z', 123457), $now), 'Invalid synthetic payment event');
paymentRejects(fn() => $payment->apply($event('evt-ref', 'approved', '2026-01-01T00:00:05Z', 0, 'other-order'), $now), 'binding mismatch');
paymentRejects(fn() => $payment->apply($event('evt-amount', 'approved', '2026-01-01T00:00:05Z', 0, 'order-fixture-1', 123455), $now), 'binding mismatch');
paymentRejects(fn() => $payment->apply($event('evt-currency', 'approved', '2026-01-01T00:00:05Z', 0, 'order-fixture-1', 123456, 'USD'), $now), 'Invalid synthetic payment event');
paymentRejects(fn() => $payment->apply($event('evt-future', 'approved', '2026-01-01T00:01:00Z'), $now), 'from the future');
$unapproved = new PaymentPreview('order-unapproved-refund', 5000);
paymentRejects(fn() => $unapproved->apply($event('evt-early-refund', 'refund', '2026-01-01T00:00:01Z', 1, 'order-unapproved-refund', 5000), $now), 'Refund conflicts');
paymentCheck($unapproved->status() === S::Pending && $unapproved->refundedMinor() === 0, 'refund cannot approve or mutate pending payment');

foreach ([
    'rejected' => S::Rejected,
    'expired' => S::Expired,
    'cancelled' => S::Cancelled,
] as $terminal => $expected) {
    $candidate = new PaymentPreview('order-' . $terminal, 5000);
    paymentCheck($candidate->apply($event('evt-' . $terminal, $terminal, '2026-01-01T00:00:01Z', 0, 'order-' . $terminal, 5000), $now) === R::Applied, $terminal . ' event');
    paymentCheck($candidate->status() === $expected, $terminal . ' terminal state');
    paymentRejects(fn() => $candidate->apply($event('evt-late-approve-' . $terminal, 'approved', '2026-01-01T00:00:02Z', 0, 'order-' . $terminal, 5000), $now), 'terminal state');
}

echo "Synthetic payment state preview: {$checks} checks passed; no persistence, provider I/O, signature validation or order mutation.\n";

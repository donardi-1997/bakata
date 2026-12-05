<?php
declare(strict_types=1);

namespace Bakata\Core\Payments;

use DateTimeImmutable;
use DateTimeZone;
use InvalidArgumentException;
use RuntimeException;

enum PaymentPreviewStatus: string
{
    case Pending = 'pending';
    case Approved = 'approved';
    case Rejected = 'rejected';
    case Expired = 'expired';
    case Cancelled = 'cancelled';
    case PartiallyRefunded = 'partially_refunded';
    case Refunded = 'refunded';
}

enum PaymentReceipt: string
{
    case Applied = 'applied';
    case Duplicate = 'duplicate';
    case Stale = 'stale';
}

/** Provider-neutral fixture event. Never construct this from a live request. */
final readonly class PaymentPreviewEvent
{
    public function __construct(
        public string $eventId,
        public string $merchantReference,
        public int $amountMinor,
        public string $currency,
        public string $status,
        public string $occurredAt,
        public int $refundedMinor = 0,
    ) {
        if (!preg_match('/\A[a-zA-Z0-9._:-]{1,128}\z/D', $eventId)
            || !preg_match('/\A[a-zA-Z0-9._:-]{1,128}\z/D', $merchantReference)
            || $amountMinor < 1 || $currency !== 'COP'
            || !in_array($status, ['pending', 'approved', 'rejected', 'expired', 'cancelled', 'refund'], true)
            || $refundedMinor < 0 || $refundedMinor > $amountMinor
            || !preg_match('/\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\z/D', $occurredAt)) {
            throw new InvalidArgumentException('Invalid synthetic payment event.');
        }
        $time = DateTimeImmutable::createFromFormat('!Y-m-d\TH:i:s\Z', $occurredAt, new DateTimeZone('UTC'));
        if (!$time || $time->format('Y-m-d\TH:i:s\Z') !== $occurredAt) {
            throw new InvalidArgumentException('Invalid synthetic payment event time.');
        }
    }

    public function fingerprint(): string
    {
        return hash('sha256', json_encode([
            $this->eventId, $this->merchantReference, $this->amountMinor, $this->currency,
            $this->status, $this->occurredAt, $this->refundedMinor,
        ], JSON_THROW_ON_ERROR));
    }

    public function time(): DateTimeImmutable
    {
        return new DateTimeImmutable($this->occurredAt, new DateTimeZone('UTC'));
    }
}

/**
 * In-memory payment state contract for synthetic tests only.
 *
 * No signature verification, persistence, provider mapping, order mutation,
 * network I/O, or authorization to mark a real order paid.
 */
final class PaymentPreview
{
    private PaymentPreviewStatus $status = PaymentPreviewStatus::Pending;
    private int $refundedMinor = 0;
    private ?DateTimeImmutable $lastEventAt = null;
    /** @var array<string, string> */
    private array $events = [];

    public function __construct(
        private readonly string $merchantReference,
        private readonly int $amountMinor,
        private readonly string $currency = 'COP',
    ) {
        if (!preg_match('/\A[a-zA-Z0-9._:-]{1,128}\z/D', $merchantReference)
            || $amountMinor < 1 || $currency !== 'COP') {
            throw new InvalidArgumentException('Invalid synthetic payment binding.');
        }
    }

    public function status(): PaymentPreviewStatus { return $this->status; }
    public function refundedMinor(): int { return $this->refundedMinor; }
    public function lastEventAt(): ?DateTimeImmutable { return $this->lastEventAt; }

    public function apply(PaymentPreviewEvent $event, DateTimeImmutable $now): PaymentReceipt
    {
        if (!hash_equals($this->merchantReference, $event->merchantReference)
            || $event->amountMinor !== $this->amountMinor || $event->currency !== $this->currency) {
            throw new RuntimeException('Synthetic payment binding mismatch.');
        }
        if ($event->time() > $now) {
            throw new RuntimeException('Synthetic payment event is from the future.');
        }
        $fingerprint = $event->fingerprint();
        if (isset($this->events[$event->eventId])) {
            if (!hash_equals($this->events[$event->eventId], $fingerprint)) {
                throw new RuntimeException('Synthetic payment event identity conflict.');
            }
            return PaymentReceipt::Duplicate;
        }

        // Remember a validly-shaped stale fixture event, but never let it
        // roll the current state back.
        if ($this->lastEventAt !== null && $event->time() < $this->lastEventAt) {
            $this->events[$event->eventId] = $fingerprint;
            return PaymentReceipt::Stale;
        }

        $next = match ($event->status) {
            'pending' => $this->pending(),
            'approved' => $this->approve(),
            'rejected' => $this->terminate(PaymentPreviewStatus::Rejected),
            'expired' => $this->terminate(PaymentPreviewStatus::Expired),
            'cancelled' => $this->terminate(PaymentPreviewStatus::Cancelled),
            'refund' => $this->refund($event->refundedMinor),
            default => throw new RuntimeException('Unsupported synthetic payment status.'),
        };
        $this->events[$event->eventId] = $fingerprint;
        $this->status = $next;
        $this->lastEventAt = $event->time();
        return PaymentReceipt::Applied;
    }

    private function pending(): PaymentPreviewStatus
    {
        if ($this->status !== PaymentPreviewStatus::Pending) {
            throw new RuntimeException('Payment status cannot regress to pending.');
        }
        return $this->status;
    }

    private function approve(): PaymentPreviewStatus
    {
        if (!in_array($this->status, [PaymentPreviewStatus::Pending, PaymentPreviewStatus::Approved], true)) {
            throw new RuntimeException('Payment approval conflicts with terminal state.');
        }
        return PaymentPreviewStatus::Approved;
    }

    private function terminate(PaymentPreviewStatus $terminal): PaymentPreviewStatus
    {
        if ($this->status !== PaymentPreviewStatus::Pending) {
            throw new RuntimeException('Payment terminal event conflicts with current state.');
        }
        return $terminal;
    }

    private function refund(int $cumulativeRefundMinor): PaymentPreviewStatus
    {
        if (!in_array($this->status, [
            PaymentPreviewStatus::Approved,
            PaymentPreviewStatus::PartiallyRefunded,
            PaymentPreviewStatus::Refunded,
        ], true) || $cumulativeRefundMinor < $this->refundedMinor) {
            throw new RuntimeException('Refund conflicts with payment state.');
        }
        $this->refundedMinor = $cumulativeRefundMinor;
        if ($cumulativeRefundMinor === $this->amountMinor) {
            return PaymentPreviewStatus::Refunded;
        }
        if ($cumulativeRefundMinor === 0) {
            throw new RuntimeException('Refund amount must be positive.');
        }
        return PaymentPreviewStatus::PartiallyRefunded;
    }
}

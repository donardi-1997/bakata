<?php
declare(strict_types=1);

namespace Bakata\Core\WhatsApp;

enum Purpose: string
{
    case Utility = 'utility';
    case Marketing = 'marketing';
    case Service = 'service';
}

/** Internal references only; never use a phone number as an identifier. */
final readonly class MessageIntent
{
    public function __construct(
        public string $id,
        public string $contactRef,
        public Purpose $purpose,
        public string $templateRef,
        public ?string $orderRef = null,
    ) {
        foreach ([$id, $contactRef, $templateRef, $orderRef] as $index => $ref) {
            if ($index === 3 && $ref === null) {
                continue;
            }
            if (!is_string($ref) || preg_match('/\A[a-zA-Z][a-zA-Z0-9._:-]{0,79}\z/', $ref) !== 1) {
                throw new \InvalidArgumentException('Invalid opaque message reference.');
            }
        }
    }

    public function fingerprint(): string
    {
        return hash('sha256', serialize([$this->contactRef, $this->purpose->value, $this->templateRef, $this->orderRef]));
    }
}

enum PreviewStatus: string
{
    case Simulated = 'simulated';
    case Blocked = 'blocked';
}

final readonly class PreviewReceipt
{
    public function __construct(
        public string $intentId,
        public string $fingerprint,
        public PreviewStatus $status,
    ) {}
}

/** Simulation-only boundary. A live transport is intentionally a different contract. */
interface PreviewProvider
{
    public function preview(MessageIntent $intent): PreviewReceipt;
}

/** Future durable stores must atomically return the first receipt per intent ID. */
interface PreviewLedger
{
    public function find(string $intentId): ?PreviewReceipt;
    public function remember(PreviewReceipt $receipt): PreviewReceipt;
}

<?php
declare(strict_types=1);

namespace Bakata\Core\WhatsApp;

final class DryRunProvider implements PreviewProvider
{
    public function preview(MessageIntent $intent): PreviewReceipt
    {
        return new PreviewReceipt($intent->id, $intent->fingerprint(), PreviewStatus::Simulated);
    }
}

/** Process-local fixture only; no database, PII, or external requests. */
final class MemoryPreviewLedger implements PreviewLedger
{
    /** @var array<string, PreviewReceipt> */
    private array $receipts = [];

    public function find(string $intentId): ?PreviewReceipt
    {
        return $this->receipts[$intentId] ?? null;
    }

    public function remember(PreviewReceipt $receipt): PreviewReceipt
    {
        return $this->receipts[$receipt->intentId] ??= $receipt;
    }
}

final class DryRun
{
    public function __construct(private readonly PreviewLedger $ledger)
    {
    }

    /** Disabled unless explicitly enabled for an offline preview; never sends. */
    public function preview(MessageIntent $intent, bool $enabled = false): PreviewReceipt
    {
        if (!$enabled) {
            return new PreviewReceipt($intent->id, $intent->fingerprint(), PreviewStatus::Blocked);
        }
        $receipt = $this->ledger->find($intent->id);
        if ($receipt === null) {
            // Deliberately not injectable: this path cannot select a live transport.
            $receipt = $this->ledger->remember((new DryRunProvider())->preview($intent));
        }
        if ($receipt->intentId !== $intent->id
            || !hash_equals($receipt->fingerprint, $intent->fingerprint())
            || $receipt->status !== PreviewStatus::Simulated) {
            throw new \DomainException('Conflicting or invalid preview receipt.');
        }
        return $receipt;
    }
}

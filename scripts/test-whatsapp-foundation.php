<?php
declare(strict_types=1);

use Bakata\Core\WhatsApp\{DryRun, MemoryPreviewLedger, MessageIntent, PreviewStatus, Purpose};

require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/WhatsApp/Contracts.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/WhatsApp/DryRun.php';

function check(bool $condition, string $label): void
{
    if (!$condition) {
        throw new RuntimeException('Failed: ' . $label);
    }
}

function rejects(callable $fn, string $type): void
{
    try {
        $fn();
    } catch (Throwable $error) {
        check($error instanceof $type, 'expected exception type');
        return;
    }
    throw new RuntimeException('Expected rejection');
}

$ledger = new MemoryPreviewLedger();
$runner = new DryRun($ledger);
$intent = new MessageIntent('msg-1', 'contact-demo', Purpose::Utility, 'order_confirmation', 'order-demo');
check($runner->preview($intent)->status === PreviewStatus::Blocked, 'default disabled');
check($ledger->find($intent->id) === null, 'blocked does not persist');
$receipt = $runner->preview($intent, true);
check($receipt->status === PreviewStatus::Simulated, 'simulation');
check($runner->preview($intent, true) === $receipt, 'idempotent replay');
check($runner->preview($intent)->status === PreviewStatus::Blocked, 'kill switch precedes replay');
$other = new MessageIntent('msg-1', 'contact-other', Purpose::Utility, 'order_confirmation', 'order-demo');
rejects(fn() => $runner->preview($other, true), DomainException::class);
rejects(fn() => new MessageIntent('msg-2', '+573000000000', Purpose::Service, 'demo'), InvalidArgumentException::class);
rejects(fn() => new MessageIntent('msg-2', 'contact-demo', Purpose::Service, "bad\nref"), InvalidArgumentException::class);
rejects(fn() => new MessageIntent(str_repeat('a',81), 'contact-demo', Purpose::Marketing, 'demo'), InvalidArgumentException::class);
check($runner->preview(new MessageIntent('msg-2', 'contact-demo', Purpose::Marketing, 'offer_demo'), true)->status === PreviewStatus::Simulated, 'marketing fixture only');
echo "WhatsApp foundation: OK\n";

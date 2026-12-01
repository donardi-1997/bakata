<?php
declare(strict_types=1);

namespace Bakata\Core\Analytics;

enum PreviewStatus: string
{
    case Disabled = 'disabled';
    case ConsentRequired = 'consent_required';
    case Excluded = 'excluded';
    case Simulated = 'simulated';
}

enum Consent: string
{
    case Unknown = 'unknown';
    case Denied = 'denied';
    case Granted = 'granted';
}

/** Synthetic evaluation only; these flags are not a production consent mechanism. */
final readonly class PreviewContext
{
    public function __construct(
        public bool $enabled = false,
        public Consent $consent = Consent::Unknown,
        public bool $excluded = true,
    ) {}
}

final readonly class PreviewResult
{
    public function __construct(public PreviewStatus $status, public ?string $fingerprint = null)
    {
    }
}

/** No transport, cookies, browser storage, hooks or persistence. */
final class Preview
{
    public static function evaluate(Event $event, PreviewContext $context = new PreviewContext()): PreviewResult
    {
        if (!$context->enabled) {
            return new PreviewResult(PreviewStatus::Disabled);
        }
        if ($context->excluded) {
            return new PreviewResult(PreviewStatus::Excluded);
        }
        if ($context->consent !== Consent::Granted) {
            return new PreviewResult(PreviewStatus::ConsentRequired);
        }
        return new PreviewResult(PreviewStatus::Simulated, $event->fingerprint());
    }
}

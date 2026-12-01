<?php
declare(strict_types=1);

namespace Bakata\Core\Analytics;

final readonly class Attribution
{
    public function __construct(public string $channel, public ?string $source, public ?string $medium,
        public ?string $campaign, public ?string $content, public ?string $term) {}

    public static function fromQuery(array $query): self
    {
        $source = AnalyticsSanitizer::utm($query['utm_source'] ?? null);
        $medium = AnalyticsSanitizer::utm($query['utm_medium'] ?? null);
        return new self(AnalyticsSanitizer::channel($source, $medium), $source, $medium,
            AnalyticsSanitizer::utm($query['utm_campaign'] ?? null), AnalyticsSanitizer::utm($query['utm_content'] ?? null),
            AnalyticsSanitizer::utm($query['utm_term'] ?? null));
    }

    public function toArray(): array
    {
        return ['channel' => $this->channel, 'source' => $this->source, 'medium' => $this->medium,
            'campaign' => $this->campaign, 'content' => $this->content, 'term' => $this->term];
    }
}

final class AttributionResolver
{
    /** No identifiers or customer data; first/last touch are opaque session dimensions only. */
    public static function resolve(?Attribution $first, Attribution $current): array
    {
        return ['first_touch' => ($first ?? $current)->toArray(), 'last_touch' => $current->toArray()];
    }
}

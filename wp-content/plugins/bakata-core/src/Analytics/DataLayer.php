<?php
declare(strict_types=1);

namespace Bakata\Core\Analytics;

final class DataLayer
{
    /** Provider-neutral, allowlisted representation. */
    public static function event(Event $event): array
    {
        return ['event' => $event->name->value, 'event_id' => $event->eventId,
            'event_source' => $event->source->value, 'event_version' => 1] + $event->attributes;
    }

    public static function script(array $events, array $consent, bool $excluded): string
    {
        if ($excluded || !ConsentManager::allows($consent, ConsentManager::ANALYTICS)) return '';
        $safe = array_map(static fn(array $event): array => array_filter($event, static fn($v) => is_scalar($v) || is_null($v)), $events);
        $json = wp_json_encode($safe, JSON_HEX_TAG | JSON_HEX_AMP | JSON_HEX_APOS | JSON_HEX_QUOT);
        return '<script type="application/json" id="bakata-analytics-datalayer">' . esc_html((string) $json) . '</script>';
    }
}

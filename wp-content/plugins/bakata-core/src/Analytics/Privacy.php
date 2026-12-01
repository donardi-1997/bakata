<?php
declare(strict_types=1);

namespace Bakata\Core\Analytics;

final class AnalyticsPrivacy
{
    public const RETENTION_DAYS = 90;
    public const CRON = 'bakata_analytics_retention';

    public static function purge(object $db, string $prefix, int $now, int $batch = 500): int
    {
        if (!method_exists($db, 'query') || !method_exists($db, 'prepare')) return 0;
        $batch = max(1, min($batch, 5000)); $cutoff = $now - self::RETENTION_DAYS * 86400; $deleted = 0;
        for ($i = 0; $i < 20; ++$i) {
            $count = $db->query($db->prepare('DELETE FROM '.$prefix.'bakata_analytics_events WHERE occurred_at < %d LIMIT %d', $cutoff, $batch));
            if (!is_int($count) || $count <= 0) break;
            $deleted += $count;
        }
        return $deleted;
    }
}

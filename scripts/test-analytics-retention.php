<?php
declare(strict_types=1);
use Bakata\Core\Analytics\AnalyticsPrivacy;
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Privacy.php';
final class RetentionDb { public array $queries=[]; public function prepare(string $sql, mixed ...$args): string { return vsprintf(str_replace(['%d','%d'],['%s','%s'],$sql),$args); } public function query(string $sql): int { $this->queries[]=$sql; return count($this->queries)===1?2:0; } }
$db = new RetentionDb(); $deleted = AnalyticsPrivacy::purge($db, 'wp_', 1800000000, 500);
if ($deleted !== 2 || count($db->queries) !== 2 || !str_contains($db->queries[0], 'LIMIT 500')) throw new RuntimeException('Retention contract failed');
echo "Analytics retention: OK\n";

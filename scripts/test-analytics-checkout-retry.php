<?php
declare(strict_types=1);

require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Event.php';
require_once __DIR__ . '/../wp-content/plugins/bakata-core/src/Analytics/Store.php';

use Bakata\Core\Analytics\{AnalyticsStore, Event, EventName, EventSource};

final class CheckoutRetryDb
{
    public bool $suppressed = false;
    public array $rows = [];

    public function suppress_errors(bool $value): bool
    {
        $previous = $this->suppressed;
        $this->suppressed = $value;
        return $previous;
    }

    public function insert(string $table, array $data, array $formats): int|false
    {
        if (isset($this->rows[$data['event_id']])) {
            if (!$this->suppressed) echo 'Duplicate event_id';
            return false;
        }
        $this->rows[$data['event_id']] = $data;
        return 1;
    }
}

foreach ([false, true] as $initial) {
    $db = new CheckoutRetryDb();
    $db->suppressed = $initial;
    $store = new AnalyticsStore($db, 'wp_');
    $event = static fn(int $amount): Event => new Event(EventName::OrderPlaced, EventSource::Commerce, str_repeat('a', 32), time(), [
        'transaction_ref' => str_repeat('b', 32), 'currency' => 'COP', 'value_minor' => $amount,
    ]);
    ob_start();
    $first = $store->record($event(8990000));
    $duplicate = $store->record($event(9990000));
    $output = ob_get_clean();
    if (!$first || $duplicate || $output !== '' || $db->suppressed !== $initial || count($db->rows) !== 1
        || json_decode(reset($db->rows)['attributes'], true)['value_minor'] !== 8990000) {
        fwrite(STDERR, "FAIL: checkout retry must keep the first receipt without printing SQL errors or changing database error settings\n");
        exit(1);
    }
}
// A write that fails for any other reason must still leave a diagnostic.
$broken = new class { public string $last_error = 'Lock wait timeout exceeded';
    public function suppress_errors(bool $value): bool { return false; }
    public function insert(string $table, array $data, array $formats): bool { return false; } };
ini_set('error_log', $log = tempnam(sys_get_temp_dir(), 'bk'));
(new AnalyticsStore($broken, 'wp_'))->record($event(1));
if (!str_contains((string) file_get_contents($log), 'Lock wait timeout')) { fwrite(STDERR, "FAIL: failed write left no diagnostic\n"); exit(1); }
$broken->last_error = "Duplicate entry 'a' for key 'event_id'";
file_put_contents($log, '');
(new AnalyticsStore($broken, 'wp_'))->record($event(1));
if (file_get_contents($log) !== '') { fwrite(STDERR, "FAIL: retried event was logged\n"); exit(1); }
$quiet = new class { public string $last_error = 'Lock wait timeout exceeded';
    public function suppress_errors(bool $value): bool { return true; }
    public function insert(string $table, array $data, array $formats): bool { return false; } };
(new AnalyticsStore($quiet, 'wp_'))->record($event(1));
if (file_get_contents($log) !== '') { fwrite(STDERR, "FAIL: caller had silenced errors but one was logged\n"); exit(1); }
unlink($log);
echo "ANALYTICS_CHECKOUT_RETRY_PASS\n";

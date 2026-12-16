<?php
declare(strict_types=1);
/* Offline D9 plane barrier (P4) + latest capacity gate (P5) for
 * VisibleCatalogPanel::persist. Exercises the real panel class against an
 * in-memory $wpdb fake implementing only the SQL surface persist uses
 * (GET_LOCK, table status/counts, payload reads, insert, transaction
 * snapshot/rollback). No WordPress, MariaDB or network required. */
require __DIR__.'/../wp-content/plugins/bakata-core/src/Intelligence/VisibleCatalogPanel.php';
use Bakata\Core\Intelligence\VisibleCatalogPanel as Panel;

if (!defined('ARRAY_A')) define('ARRAY_A', 'ARRAY_A');
if (!defined('DB_NAME')) define('DB_NAME', 'd9_barrier_fixture');

function ck(bool $ok, string $label): void
{
    if (!$ok) throw new RuntimeException('Assertion failed: '.$label);
}

final class D9FakeWpdb
{
    public string $prefix = 'wp_';
    public string $last_error = '';
    public bool $existsFlag = true;
    /** @var array<int,array<string,mixed>> */
    public array $store = [];
    public bool $locked = false;
    /** Invoked once from the first insert(); used to simulate a racing writer. */
    public $onInsert = null;
    private ?array $snapshot = null;

    public function suppress_errors(bool $suppress = true): bool
    {
        return false;
    }
    public function esc_like($value): string
    {
        return addcslashes((string)$value, '%_\\');
    }
    public function get_charset_collate(): string
    {
        return '';
    }
    public function prepare($query, ...$args)
    {
        $i = 0;
        return preg_replace_callback('/%[sd]/', static function ($m) use (&$i, $args) {
            $a = $args[$i++] ?? '';
            return $m[0] === '%d' ? (string)(int)$a : "'".(string)$a."'";
        }, (string)$query);
    }
    private function identityArg(string $query): ?string
    {
        return preg_match("/identity='([a-f0-9]{64})'/", $query, $m) === 1 ? $m[1] : null;
    }
    public function get_var($query = null)
    {
        $this->last_error = '';
        $q = (string)$query;
        if (str_contains($q, 'GET_LOCK')) {
            if ($this->locked) return '0';
            $this->locked = true;
            return '1';
        }
        if (str_contains($q, 'RELEASE_LOCK')) {
            $this->locked = false;
            return '1';
        }
        if (str_contains($q, 'SHOW TABLES LIKE')) {
            return $this->existsFlag ? 'wp_bakata_visible_catalog' : null;
        }
        if (str_contains($q, 'COUNT(DISTINCT identity)')) {
            $seen = [];
            foreach ($this->store as $row) $seen[$row['identity']] = true;
            return (string)count($seen);
        }
        if (str_contains($q, 'SELECT COUNT(*)')) {
            return (string)count($this->store);
        }
        if (str_contains($q, 'SELECT digest FROM')) {
            $identity = $this->identityArg($q);
            $at = preg_match("/observed_at='([^']+)'/", $q, $m) === 1 ? $m[1] : null;
            foreach ($this->store as $row) {
                if ($row['identity'] === $identity && $row['observed_at'] === $at) return $row['digest'];
            }
            return null;
        }
        return null;
    }
    public function get_row($query, $output = null)
    {
        $this->last_error = '';
        $q = (string)$query;
        if (str_contains($q, 'SHOW TABLE STATUS')) return ['Engine' => 'InnoDB'];
        if (str_contains($q, 'ORDER BY observed_at DESC LIMIT 1')) {
            $identity = $this->identityArg($q);
            $latest = null;
            foreach ($this->store as $row) {
                if ($row['identity'] !== $identity) continue;
                if ($latest === null || $row['observed_at'] > $latest['observed_at']) $latest = $row;
            }
            return $latest === null ? null : [
                'identity' => $latest['identity'], 'observed_at' => $latest['observed_at'],
                'payload' => $latest['payload'], 'digest' => $latest['digest'],
            ];
        }
        return null;
    }
    public function get_results($query, $output = null)
    {
        $this->last_error = '';
        $q = (string)$query;
        if (str_contains($q, 'SELECT payload,digest FROM')) {
            $identity = $this->identityArg($q);
            $rows = [];
            foreach ($this->store as $row) {
                if ($row['identity'] === $identity) {
                    $rows[] = ['payload' => $row['payload'], 'digest' => $row['digest']];
                }
            }
            return $rows;
        }
        return [];
    }
    public function query($sql)
    {
        $this->last_error = '';
        $q = trim((string)$sql);
        if ($q === 'START TRANSACTION') {
            $this->snapshot = $this->store;
            return 0;
        }
        if ($q === 'COMMIT') {
            $this->snapshot = null;
            return 0;
        }
        if ($q === 'ROLLBACK') {
            if ($this->snapshot !== null) $this->store = $this->snapshot;
            $this->snapshot = null;
            return 0;
        }
        if (str_contains($q, 'CREATE TABLE')) {
            $this->existsFlag = true;
            return 1;
        }
        return 0;
    }
    public function insert($table, $data, $format = null)
    {
        $this->last_error = '';
        foreach ($this->store as $row) {
            if ($row['identity'] === $data['identity'] && $row['observed_at'] === $data['observed_at']) {
                $this->last_error = 'Duplicate entry';
                return false;
            }
        }
        $this->store[] = $data;
        if ($this->onInsert !== null) {
            $hook = $this->onInsert;
            $this->onInsert = null;
            $hook();
        }
        return 1;
    }
    public function seedRaw(array $payloadRow, string $observedAt): void
    {
        $payload = json_encode($payloadRow, JSON_THROW_ON_ERROR | JSON_UNESCAPED_UNICODE);
        $this->store[] = [
            'identity' => hash('sha256', json_encode([$payloadRow['store'], $payloadRow['external_id']], JSON_THROW_ON_ERROR)),
            'observed_at' => $observedAt, 'payload' => $payload,
            'digest' => hash('sha256', $payload), 'operator_id' => 1,
        ];
    }
}

$now = time();
$t0 = gmdate('Y-m-d\TH:i:s', $now - 3600).'.000Z';
$t1 = gmdate('Y-m-d\TH:i:s', $now - 1800).'.000Z';
$t2 = gmdate('Y-m-d\TH:i:s', $now - 60).'.000Z';

function freshDb(): D9FakeWpdb
{
    $db = new D9FakeWpdb();
    $GLOBALS['wpdb'] = $db;
    return $db;
}
function payloadRow(int $id, string $plane, string $supplierStoreId = '1'): array
{
    $row = ['external_id' => (string)$id, 'sku' => 'S-'.$id, 'title' => 'Fixture '.$id,
        'display_price' => '1.000', 'suggested_price' => '2.000', 'display_stock' => '5',
        'category' => 'Cocina', 'warehouse' => 'Norte', 'store' => 'bakata.store'];
    if ($plane === 'v2') $row['supplier_store_id'] = $supplierStoreId;
    return $row;
}
function decodedRows(array $rows, string $at, string $plane, int $now): array
{
    $data = ['schema' => $plane === 'v2' ? 'bakata-dropify-visible-v2' : 'bakata-dropify-visible-v1',
        'captured_at' => $at, 'rows' => $rows];
    return Panel::decode(json_encode($data, JSON_THROW_ON_ERROR), $now);
}
function expectThrow(callable $fn, string $class, string $message, string $label): void
{
    try {
        $fn();
    } catch (\Throwable $e) {
        ck($e instanceof $class && $e->getMessage() === $message,
            $label.' (got '.get_class($e).': '.$e->getMessage().')');
        return;
    }
    throw new RuntimeException('Assertion failed (no throw): '.$label);
}

// --- Same plane v1: insert, newer update, exact readback, idempotent replay.
$db = freshDb();
$identity96 = hash('sha256', json_encode(['bakata.store', '96'], JSON_THROW_ON_ERROR));
$first = decodedRows([payloadRow(96, 'v1')], $t0, 'v1', $now);
ck(Panel::persist($first, 1) === ['inserted' => 1, 'replayed' => 0], 'v1 first insert');
$secondRow = payloadRow(96, 'v1'); $secondRow['display_price'] = '3.000';
$second = decodedRows([$secondRow], $t1, 'v1', $now);
ck(Panel::persist($second, 1) === ['inserted' => 1, 'replayed' => 0], 'v1 same-plane update');
$latest = Panel::observedLatest($identity96);
ck($latest !== null && $latest['observed_at'] === $t1 && $latest['digest'] === $second[0]['digest']
    && $latest['payload'] === $second[0]['payload'], 'v1 exact readback of latest');
ck(Panel::persist($second, 1) === ['inserted' => 0, 'replayed' => 1], 'v1 replay idempotent');
ck(count($db->store) === 2, 'v1 replay wrote nothing new');
echo "D9 same-plane v1 insert, update, exact readback and replay PASS\n";

// --- v1 -> v2 on the same identity rejects the whole batch (no substitution).
$attemptV2 = decodedRows([payloadRow(96, 'v2')], $t2, 'v2', $now);
expectThrow(static fn() => Panel::persist($attemptV2, 1),
    \InvalidArgumentException::class, 'D9-PLANE-MIX', 'v1 then v2 rejected');
ck(count($db->store) === 2, 'v1->v2 wrote nothing');
$latest = Panel::observedLatest($identity96);
$latestPayload = json_decode($latest['payload'], true, JSON_THROW_ON_ERROR);
ck($latest['observed_at'] === $t1 && !isset($latestPayload['supplier_store_id']),
    'v1->v2 latest not substituted');
echo "D9 v1->v2 rejection without partial write or latest substitution PASS\n";

// --- v2 -> v1 reverse, and same-plane v2 continuation is allowed.
$db = freshDb();
$identity97 = hash('sha256', json_encode(['bakata.store', '97'], JSON_THROW_ON_ERROR));
$firstV2 = decodedRows([payloadRow(97, 'v2')], $t0, 'v2', $now);
ck(Panel::persist($firstV2, 1) === ['inserted' => 1, 'replayed' => 0], 'v2 first insert');
$attemptV1 = decodedRows([payloadRow(97, 'v1')], $t1, 'v1', $now);
expectThrow(static fn() => Panel::persist($attemptV1, 1),
    \InvalidArgumentException::class, 'D9-PLANE-MIX', 'v2 then v1 rejected');
ck(count($db->store) === 1, 'v2->v1 wrote nothing');
$latest = Panel::observedLatest($identity97);
ck($latest['observed_at'] === $t0, 'v2->v1 latest not substituted');
$secondV2 = decodedRows([payloadRow(97, 'v2')], $t1, 'v2', $now);
ck(Panel::persist($secondV2, 1) === ['inserted' => 1, 'replayed' => 0], 'v2 same-plane update');
$latest = Panel::observedLatest($identity97);
ck($latest['observed_at'] === $t1 && $latest['payload'] === $secondV2[0]['payload'],
    'v2 exact readback of latest');
echo "D9 v2->v1 rejection and same-plane v2 PASS\n";

// --- Supplier consistency per identity (SubQ option B): v2 is schema-classified,
// so any pattern-valid supplier_store_id opens a new identity; the first write
// then fixes that identity's supplier and later writes for it must match.
$db = freshDb();
$identity602 = hash('sha256', json_encode(['bakata.store', '602'], JSON_THROW_ON_ERROR));
$seed91 = decodedRows([payloadRow(602, 'v2', '91')], $t0, 'v2', $now);
ck(Panel::persist($seed91, 1) === ['inserted' => 1, 'replayed' => 0], 'v2 supplier 91 first insert');
$latest = Panel::observedLatest($identity602);
ck($latest !== null && $latest['observed_at'] === $t0 && $latest['payload'] === $seed91[0]['payload']
    && $latest['digest'] === $seed91[0]['digest'], 'v2 supplier 91 exact readback');
$attempt1 = decodedRows([payloadRow(602, 'v2', '1')], $t1, 'v2', $now);
expectThrow(static fn() => Panel::persist($attempt1, 1),
    \InvalidArgumentException::class, 'D9-PLANE-MIX', 'same identity 91 then 1 rejected');
ck(count($db->store) === 1, '91->1 wrote nothing');
$latest = Panel::observedLatest($identity602);
ck($latest['observed_at'] === $t0 && $latest['payload'] === $seed91[0]['payload'],
    '91->1 latest intact (supplier 91)');
ck(Panel::persist($seed91, 1) === ['inserted' => 0, 'replayed' => 1], 'same supplier 91 replay idempotent');
ck(count($db->store) === 1, 'same supplier replay wrote nothing new');
echo "D9 supplier-per-identity 91 seed, 91->1 rejection and same-supplier replay PASS\n";

$db = freshDb();
$mixedSupplier = array_merge(decodedRows([payloadRow(603, 'v2', '91')], $t0, 'v2', $now),
    decodedRows([payloadRow(603, 'v2', '1')], $t1, 'v2', $now));
expectThrow(static fn() => Panel::persist($mixedSupplier, 1),
    \InvalidArgumentException::class, 'D9-PLANE-MIX', 'mixed supplier same-identity batch rejected');
ck(count($db->store) === 0, 'mixed supplier batch wrote nothing');
$sameSupplierBatch = array_merge(decodedRows([payloadRow(606, 'v2', '91')], $t0, 'v2', $now),
    decodedRows([payloadRow(606, 'v2', '91')], $t1, 'v2', $now));
ck(Panel::persist($sameSupplierBatch, 1) === ['inserted' => 2, 'replayed' => 0],
    'same identity same supplier batch accepted');
ck(count($db->store) === 2, 'same supplier batch rows persisted');
echo "D9 mixed-supplier batch rejection and same-supplier batch PASS\n";

$db = freshDb();
$twoIdentities = array_merge(decodedRows([payloadRow(604, 'v2', '91')], $t0, 'v2', $now),
    decodedRows([payloadRow(605, 'v2', '1')], $t0, 'v2', $now));
ck(Panel::persist($twoIdentities, 1) === ['inserted' => 2, 'replayed' => 0],
    'distinct identities with suppliers 91 and 1 accepted');
ck(count($db->store) === 2, 'two-identity supplier batch persisted');
echo "D9 distinct identities with different suppliers PASS\n";

// --- Mixed batch (disjoint identities and same identity) rejects atomically.
$db = freshDb();
$mixed = array_merge(decodedRows([payloadRow(201, 'v1')], $t0, 'v1', $now),
    decodedRows([payloadRow(202, 'v2')], $t0, 'v2', $now));
expectThrow(static fn() => Panel::persist($mixed, 1),
    \InvalidArgumentException::class, 'D9-PLANE-MIX', 'mixed disjoint batch rejected');
ck(count($db->store) === 0, 'mixed disjoint batch wrote nothing');
$mixedSame = array_merge(decodedRows([payloadRow(201, 'v1')], $t0, 'v1', $now),
    decodedRows([payloadRow(201, 'v2')], $t1, 'v2', $now));
expectThrow(static fn() => Panel::persist($mixedSame, 1),
    \InvalidArgumentException::class, 'D9-PLANE-MIX', 'mixed same-identity batch rejected');
ck(count($db->store) === 0, 'mixed same-identity batch wrote nothing');
echo "D9 mixed batch rejection PASS\n";

// --- Indeterminate provenance: malformed supplier store, extra field, bad digest.
$db = freshDb();
$malformedSuppliers = ['0', '01', '', ' 91', '91 '];
foreach ($malformedSuppliers as $i => $badSupplier) {
    $badId = 701 + $i;
    $bad = payloadRow($badId, 'v2'); $bad['supplier_store_id'] = $badSupplier;
    $badPayload = json_encode($bad, JSON_THROW_ON_ERROR | JSON_UNESCAPED_UNICODE);
    $badRow = ['identity' => hash('sha256', json_encode(['bakata.store', (string)$badId], JSON_THROW_ON_ERROR)),
        'observed_at' => $t0, 'payload' => $badPayload, 'digest' => hash('sha256', $badPayload)];
    expectThrow(static fn() => Panel::persist([$badRow], 1),
        \InvalidArgumentException::class, 'D9-PLANE-MIX', 'malformed supplier store rejected: '.json_encode($badSupplier));
}
$badInt = payloadRow(710, 'v2'); $badInt['supplier_store_id'] = 91;
$badIntPayload = json_encode($badInt, JSON_THROW_ON_ERROR | JSON_UNESCAPED_UNICODE);
$badIntRow = ['identity' => hash('sha256', json_encode(['bakata.store', '710'], JSON_THROW_ON_ERROR)),
    'observed_at' => $t0, 'payload' => $badIntPayload, 'digest' => hash('sha256', $badIntPayload)];
expectThrow(static fn() => Panel::persist([$badIntRow], 1),
    \InvalidArgumentException::class, 'D9-PLANE-MIX', 'non-string supplier store rejected');
$extra = payloadRow(302, 'v1'); $extra['unexpected'] = 'x';
$extraPayload = json_encode($extra, JSON_THROW_ON_ERROR | JSON_UNESCAPED_UNICODE);
$extraRow = ['identity' => hash('sha256', json_encode(['bakata.store', '302'], JSON_THROW_ON_ERROR)),
    'observed_at' => $t0, 'payload' => $extraPayload, 'digest' => hash('sha256', $extraPayload)];
expectThrow(static fn() => Panel::persist([$extraRow], 1),
    \InvalidArgumentException::class, 'D9-PLANE-MIX', 'extra-field payload rejected');
$goodRow = decodedRows([payloadRow(303, 'v1')], $t0, 'v1', $now)[0];
$goodRow['digest'] = str_repeat('0', 64);
expectThrow(static fn() => Panel::persist([$goodRow], 1),
    \InvalidArgumentException::class, 'D9-PLANE-MIX', 'digest-incoherent row rejected');
ck(count($db->store) === 0, 'indeterminate batches wrote nothing');
echo "D9 indeterminate provenance rejection PASS\n";

// --- Pre-barrier mixed history: any other-plane row blocks (not only latest).
$db = freshDb();
$db->seedRaw(payloadRow(401, 'v1'), $t0);
$db->seedRaw(payloadRow(401, 'v2'), $t1);
expectThrow(static fn() => Panel::persist(decodedRows([payloadRow(401, 'v1')], $t2, 'v1', $now), 1),
    \InvalidArgumentException::class, 'D9-PLANE-MIX', 'v1 over mixed history rejected');
expectThrow(static fn() => Panel::persist(decodedRows([payloadRow(401, 'v2')], $t2, 'v2', $now), 1),
    \InvalidArgumentException::class, 'D9-PLANE-MIX', 'v2 over mixed history rejected');
ck(count($db->store) === 2, 'mixed history wrote nothing');
$db2 = freshDb();
$foreignExisting = payloadRow(402, 'v2'); $foreignExisting['supplier_store_id'] = '2';
$db2->seedRaw($foreignExisting, $t0);
expectThrow(static fn() => Panel::persist(decodedRows([payloadRow(402, 'v2')], $t1, 'v2', $now), 1),
    \InvalidArgumentException::class, 'D9-PLANE-MIX', 'supplier-mismatched existing row rejected');
ck(count($db2->store) === 1, 'supplier-mismatched existing wrote nothing');
ck(Panel::persist(decodedRows([payloadRow(402, 'v2', '2')], $t1, 'v2', $now), 1)
    === ['inserted' => 1, 'replayed' => 0], 'same-supplier continuation over existing row accepted');
ck(count($db2->store) === 2, 'same-supplier continuation persisted');
echo "D9 existing-history barrier PASS\n";

// --- P5 capacity: 9999 latest + 2 new rejects all; +1 passes; replay is free.
$db = freshDb();
for ($base = 0; $base < 9999; $base += 100) {
    $rows = [];
    for ($i = $base; $i < min($base + 100, 9999); $i++) $rows[] = payloadRow(100000 + $i, 'v1');
    foreach (decodedRows($rows, $t0, 'v1', $now) as $row) {
        $db->store[] = $row + ['operator_id' => 1];
    }
}
ck(count($db->store) === 9999, 'seeded 9999 latest identities');
$twoNew = decodedRows([payloadRow(200001, 'v1'), payloadRow(200002, 'v1')], $t1, 'v1', $now);
expectThrow(static fn() => Panel::persist($twoNew, 1),
    \InvalidArgumentException::class, 'CAPACITY-WP-LATEST', '9999 + 2 new identities rejected');
ck(count($db->store) === 9999, 'capacity rejection wrote nothing (no partial batch)');
$oneNew = decodedRows([payloadRow(200001, 'v1')], $t1, 'v1', $now);
ck(Panel::persist($oneNew, 1) === ['inserted' => 1, 'replayed' => 0], '9999 + 1 new identity passes');
ck(count($db->store) === 10000, 'now at 10000 latest');
ck(Panel::persist($oneNew, 1) === ['inserted' => 0, 'replayed' => 1],
    'replay at capacity does not count double');
$anotherNew = decodedRows([payloadRow(200002, 'v1')], $t2, 'v1', $now);
expectThrow(static fn() => Panel::persist($anotherNew, 1),
    \InvalidArgumentException::class, 'CAPACITY-WP-LATEST', '10000 + 1 new identity rejected');
ck(count($db->store) === 10000, 'over-capacity batch wrote nothing');
echo "P5 latest capacity gate (9999+2 reject, +1 pass, replay free) PASS\n";

// --- Lock: held lock yields Busy with no writes; a racing writer attempted
// from inside the first insert cannot acquire the lock (no check outside it).
$db = freshDb();
$db->locked = true;
expectThrow(static fn() => Panel::persist(decodedRows([payloadRow(501, 'v1')], $t0, 'v1', $now), 1),
    \RuntimeException::class, 'Busy', 'held lock yields Busy');
ck(count($db->store) === 0 && $db->locked, 'Busy wrote nothing and did not release foreign lock');
$db->locked = false;
$raceResult = 'not-attempted';
$db->onInsert = static function () use ($db, &$raceResult, $t1, $now): void {
    try {
        Panel::persist(decodedRows([payloadRow(502, 'v1')], $t1, 'v1', $now), 1);
        $raceResult = 'inserted';
    } catch (\RuntimeException $e) {
        $raceResult = $e->getMessage();
    }
};
ck(Panel::persist(decodedRows([payloadRow(501, 'v1')], $t0, 'v1', $now), 1)
    === ['inserted' => 1, 'replayed' => 0], 'outer persist succeeds under lock');
ck($raceResult === 'Busy', 'racing writer inside lock rejected with Busy');
ck(count($db->store) === 1 && !$db->locked, 'only outer row persisted; lock released after');
echo "D9 lock mutual exclusion (simulated race inside insert) PASS\n";

echo "Visible catalog D9 barrier and capacity PASS\n";

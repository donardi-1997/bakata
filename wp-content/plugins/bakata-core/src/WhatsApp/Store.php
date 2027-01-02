<?php
declare(strict_types=1);

namespace Bakata\Core\WhatsApp;

/**
 * Minimal SQL layer with two engines: PDO (SQLite in tests) and $wpdb (MariaDB at runtime).
 * Placeholders are positional `?`; never put a literal `?` inside SQL strings.
 */
interface Db
{
    public function table(string $name): string;
    public function driver(): string;
    /** @param list<mixed> $params */
    public function exec(string $sql, array $params = []): int;
    /** @param list<mixed> $params @return list<array<string,mixed>> */
    public function all(string $sql, array $params = []): array;
    /** @param list<mixed> $params @return array<string,mixed>|null */
    public function one(string $sql, array $params = []): ?array;
    /** Insert a row; with $ignore a unique-key collision returns 0 instead of failing (atomic dedup). */
    public function insert(string $table, array $row, bool $ignore = false): int;
    /** @param array<string,mixed> $set @param array<string,mixed> $where equality conditions */
    public function update(string $table, array $set, array $where): int;
    public function transaction(callable $fn): mixed;
}

abstract class SqlDb implements Db
{
    public function __construct(protected string $prefix) {}

    public function table(string $name): string
    {
        if (preg_match('/\A[a-z_]{1,40}\z/', $name) !== 1) {
            throw new \InvalidArgumentException('Invalid table name.');
        }
        return $this->prefix . 'bcc_' . $name;
    }

    protected static function column(string $name): string
    {
        if (preg_match('/\A[a-z_][a-z0-9_]{0,40}\z/', $name) !== 1) {
            throw new \InvalidArgumentException('Invalid column name.');
        }
        return $name;
    }

    abstract protected function lastId(): int;

    public function insert(string $table, array $row, bool $ignore = false): int
    {
        $cols = array_map([self::class, 'column'], array_keys($row));
        $verb = $ignore ? ($this->driver() === 'sqlite' ? 'INSERT OR IGNORE' : 'INSERT IGNORE') : 'INSERT';
        $sql = $verb . ' INTO ' . $this->table($table) . ' (' . implode(',', $cols) . ') VALUES ('
            . implode(',', array_fill(0, count($cols), '?')) . ')';
        return $this->exec($sql, array_values($row)) > 0 ? $this->lastId() : 0;
    }

    public function update(string $table, array $set, array $where): int
    {
        if ($set === [] || $where === []) {
            throw new \InvalidArgumentException('Update needs values and conditions.');
        }
        $sql = 'UPDATE ' . $this->table($table) . ' SET '
            . implode(',', array_map(static fn($c) => self::column($c) . '=?', array_keys($set)))
            . ' WHERE ' . implode(' AND ', array_map(static fn($c) => self::column($c) . '=?', array_keys($where)));
        return $this->exec($sql, [...array_values($set), ...array_values($where)]);
    }

    public function one(string $sql, array $params = []): ?array
    {
        return $this->all($sql, $params)[0] ?? null;
    }
}

final class PdoDb extends SqlDb
{
    public function __construct(private \PDO $pdo, string $prefix = 'wp_')
    {
        parent::__construct($prefix);
        $pdo->setAttribute(\PDO::ATTR_ERRMODE, \PDO::ERRMODE_EXCEPTION);
        $pdo->setAttribute(\PDO::ATTR_DEFAULT_FETCH_MODE, \PDO::FETCH_ASSOC);
        if ($this->driver() === 'sqlite') {
            $pdo->exec('PRAGMA foreign_keys=ON');
        }
    }

    public static function memory(): self
    {
        return new self(new \PDO('sqlite::memory:'));
    }

    public function driver(): string
    {
        return $this->pdo->getAttribute(\PDO::ATTR_DRIVER_NAME) === 'sqlite' ? 'sqlite' : 'mysql';
    }

    public function exec(string $sql, array $params = []): int
    {
        $st = $this->pdo->prepare($sql);
        $st->execute(array_values($params));
        return $st->rowCount();
    }

    public function all(string $sql, array $params = []): array
    {
        $st = $this->pdo->prepare($sql);
        $st->execute(array_values($params));
        return $st->fetchAll();
    }

    protected function lastId(): int
    {
        return (int) $this->pdo->lastInsertId();
    }

    private int $depth = 0;

    public function transaction(callable $fn): mixed
    {
        if ($this->depth > 0) { // nested: join the outer transaction; an exception unwinds to the outermost one
            $this->depth++;
            try { return $fn($this); } finally { $this->depth--; }
        }
        $this->pdo->beginTransaction();
        $this->depth = 1;
        try {
            $result = $fn($this);
            $this->pdo->commit();
            return $result;
        } catch (\Throwable $e) {
            $this->pdo->rollBack();
            throw $e;
        } finally {
            $this->depth = 0;
        }
    }
}

final class WpdbDb extends SqlDb
{
    private int $depth = 0;

    public function __construct(private object $wpdb)
    {
        parent::__construct((string) $wpdb->prefix);
    }

    public function driver(): string
    {
        return 'mysql';
    }

    /** Bind positional placeholders through $wpdb->prepare, one value at a time. */
    private function bind(string $sql, array $params): string
    {
        if (substr_count($sql, '?') !== count($params)) {
            throw new \InvalidArgumentException('Placeholder count mismatch.');
        }
        $i = 0;
        return (string) preg_replace_callback('/\?/', function () use (&$i, $params): string {
            $v = $params[$i++];
            if ($v === null) { return 'NULL'; }
            if (is_bool($v)) { return $v ? '1' : '0'; }
            if (is_int($v)) { return (string) $v; }
            return $this->wpdb->prepare('%s', (string) $v);
        }, $sql);
    }

    public function exec(string $sql, array $params = []): int
    {
        $result = $this->wpdb->query($this->bind($sql, $params));
        if ($result === false) {
            throw new \RuntimeException('Database error in BCC store.');
        }
        return (int) $result;
    }

    public function all(string $sql, array $params = []): array
    {
        $rows = $this->wpdb->get_results($this->bind($sql, $params), ARRAY_A);
        if ($this->wpdb->last_error !== '') {
            throw new \RuntimeException('Database error in BCC store.');
        }
        return is_array($rows) ? $rows : [];
    }

    protected function lastId(): int
    {
        return (int) $this->wpdb->insert_id;
    }

    public function transaction(callable $fn): mixed
    {
        if ($this->depth++ === 0) { $this->exec('START TRANSACTION'); }
        try {
            $result = $fn($this);
            if (--$this->depth === 0) { $this->exec('COMMIT'); }
            return $result;
        } catch (\Throwable $e) {
            if ($this->depth > 0 && --$this->depth === 0) { $this->exec('ROLLBACK'); }
            $this->depth = 0;
            throw $e;
        }
    }
}

/**
 * Dialect-aware schema. Column types: pk, s:N (varchar), text, int (nullable), n (int not null default 0).
 * Versioned migrations are append-only; never edit a released version, add a new one.
 */
final class Schema
{
    public const VERSION = 3;

    /** @return array<string,array{cols:array<string,string>,unique?:list<list<string>>,index?:list<list<string>>}> */
    public static function v1(): array
    {
        return [
            'contacts' => ['cols' => ['id' => 'pk', 'bsuid' => 's:140', 'phone_hash' => 's:64', 'phone_enc' => 'text',
                'phone_last4' => 's:4', 'name' => 's:120', 'username' => 's:64', 'wp_user_id' => 'int', 'tags' => 's:255',
                'last_inbound_at' => 'int', 'created_at' => 'n', 'updated_at' => 'n'],
                'unique' => [['bsuid'], ['phone_hash']], 'index' => [['last_inbound_at']]],
            'conversations' => ['cols' => ['id' => 'pk', 'contact_id' => 'n', 'open_key' => 'int', 'status' => 's:16',
                'mode' => 's:16', 'assigned_to' => 'int', 'unread' => 'n', 'last_message_at' => 'n', 'last_preview' => 's:160',
                'created_at' => 'n', 'updated_at' => 'n'],
                'unique' => [['open_key']], 'index' => [['contact_id'], ['status', 'last_message_at'], ['assigned_to']]],
            'messages' => ['cols' => ['id' => 'pk', 'conversation_id' => 'n', 'contact_id' => 'n', 'direction' => 's:3',
                'wamid' => 's:191', 'type' => 's:20', 'body' => 'text', 'media' => 'text', 'status' => 's:16', 'author' => 's:40',
                'outbox_id' => 'int', 'error_code' => 'int', 'created_at' => 'n', 'updated_at' => 'n'],
                'unique' => [['wamid']], 'index' => [['conversation_id', 'id'], ['contact_id']]],
            'inbox' => ['cols' => ['id' => 'pk', 'event_key' => 's:191', 'kind' => 's:20', 'payload' => 'text', 'status' => 's:12',
                'attempts' => 'n', 'next_attempt_at' => 'n', 'locked_until' => 'n', 'lock_token' => 's:32', 'error' => 's:255',
                'created_at' => 'n', 'updated_at' => 'n'],
                'unique' => [['event_key']], 'index' => [['status', 'next_attempt_at']]],
            'outbox' => ['cols' => ['id' => 'pk', 'intent_key' => 's:191', 'contact_id' => 'n', 'conversation_id' => 'int',
                'purpose' => 's:16', 'kind' => 's:16', 'payload' => 'text', 'source' => 's:32', 'order_id' => 'int',
                'status' => 's:16', 'attempts' => 'n', 'next_attempt_at' => 'n', 'locked_until' => 'n', 'lock_token' => 's:32',
                'wamid' => 's:191', 'error_code' => 'int', 'error' => 's:255', 'pricing_category' => 's:40', 'cost_minor' => 'n',
                'created_at' => 'n', 'updated_at' => 'n'],
                'unique' => [['intent_key']], 'index' => [['status', 'next_attempt_at'], ['wamid'], ['contact_id', 'purpose', 'created_at'], ['order_id']]],
            'consents' => ['cols' => ['id' => 'pk', 'contact_id' => 'n', 'purpose' => 's:16', 'granted' => 'n', 'source' => 's:32',
                'evidence' => 'text', 'actor' => 's:40', 'created_at' => 'n'],
                'index' => [['contact_id', 'purpose', 'id']]],
            'suppression' => ['cols' => ['id' => 'pk', 'subject' => 's:64', 'scope' => 's:16', 'reason' => 's:32', 'created_at' => 'n'],
                'unique' => [['subject', 'scope']]],
            'templates' => ['cols' => ['id' => 'pk', 'name' => 's:128', 'language' => 's:10', 'category' => 's:20', 'status' => 's:20',
                'purpose' => 's:16', 'components' => 'text', 'quality' => 's:20', 'meta_id' => 's:40', 'reason' => 's:200', 'synced_at' => 'n'],
                'unique' => [['name', 'language']]],
            'audit' => ['cols' => ['id' => 'pk', 'at' => 'n', 'actor' => 's:40', 'action' => 's:64', 'object_type' => 's:32',
                'object_id' => 's:64', 'detail' => 'text'],
                'index' => [['at'], ['object_type', 'object_id']]],
            'order_events' => ['cols' => ['id' => 'pk', 'dedupe_key' => 's:191', 'order_id' => 'n', 'contact_id' => 'int', 'kind' => 's:32',
                'detail' => 'text', 'created_at' => 'n'],
                'unique' => [['dedupe_key']], 'index' => [['order_id', 'id']]],
            'attributions' => ['cols' => ['id' => 'pk', 'order_id' => 'n', 'contact_id' => 'int', 'source' => 's:32', 'outbox_id' => 'int',
                'revenue_minor' => 'n', 'created_at' => 'n'],
                'unique' => [['order_id', 'source']], 'index' => [['source', 'created_at']]],
            'carts' => ['cols' => ['id' => 'pk', 'cart_key' => 's:64', 'contact_id' => 'int', 'wp_user_id' => 'int', 'total_minor' => 'n',
                'items' => 'text', 'status' => 's:16', 'reminded_at' => 'int', 'order_id' => 'int', 'created_at' => 'n', 'updated_at' => 'n'],
                'unique' => [['cart_key']], 'index' => [['status', 'updated_at']]],
            'campaigns' => ['cols' => ['id' => 'pk', 'name' => 's:120', 'template' => 's:128', 'language' => 's:10', 'segment' => 'text',
                'status' => 's:16', 'created_by' => 'int', 'approved_by' => 'int', 'approved_at' => 'int', 'scheduled_at' => 'int',
                'stats' => 'text', 'created_at' => 'n', 'updated_at' => 'n'],
                'index' => [['status']]],
            'counters' => ['cols' => ['id' => 'pk', 'k' => 's:100', 'n' => 'n', 'expires_at' => 'n'], 'unique' => [['k']]],
        ];
    }

    /** Operator automations and their runs. @return array<string,array{cols:array<string,string>,unique?:list<list<string>>,index?:list<list<string>>}> */
    public static function v2(): array
    {
        return [
            'workflows' => ['cols' => ['id' => 'pk', 'name' => 's:120', 'status' => 's:12', 'trigger_type' => 's:32', 'graph' => 'text',
                'revision' => 'n', 'created_by' => 'int', 'created_at' => 'n', 'updated_at' => 'n', 'active_since' => 'n'],
                'index' => [['status', 'trigger_type']]],
            'workflow_runs' => ['cols' => ['id' => 'pk', 'workflow_id' => 'n', 'revision' => 'n', 'event_key' => 's:191', 'contact_id' => 'int',
                'conversation_id' => 'int', 'status' => 's:12', 'node' => 's:24', 'step' => 'n', 'resume_at' => 'n', 'context' => 'text',
                'log' => 'text', 'created_at' => 'n', 'updated_at' => 'n'],
                'unique' => [['event_key']], 'index' => [['status', 'resume_at'], ['workflow_id', 'id'], ['contact_id']]],
        ];
    }

    /** Files received from customers, see MediaLibrary. @return array<string,array{cols:array<string,string>,unique?:list<list<string>>,index?:list<list<string>>}> */
    public static function v3(): array
    {
        return [
            'media_files' => ['cols' => ['id' => 'pk', 'message_id' => 'n', 'contact_id' => 'n', 'file' => 's:64', 'mime' => 's:100', 'size' => 'n',
                'sha256' => 's:64', 'status' => 's:16', 'attempts' => 'n', 'next_attempt_at' => 'n', 'created_at' => 'n', 'updated_at' => 'n'],
                'unique' => [['message_id'], ['file']], 'index' => [['status', 'next_attempt_at'], ['contact_id']]],
        ];
    }

    /** @param array{cols:array<string,string>,unique?:list<list<string>>,index?:list<list<string>>} $def @return list<string> */
    public static function ddl(Db $db, string $name, array $def, string $collate = ''): array
    {
        $sqlite = $db->driver() === 'sqlite';
        $cols = [];
        foreach ($def['cols'] as $col => $type) {
            $cols[] = $col . ' ' . match (true) {
                $type === 'pk' => $sqlite ? 'INTEGER PRIMARY KEY AUTOINCREMENT' : 'BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY',
                $type === 'text' => $sqlite ? 'TEXT NULL' : 'MEDIUMTEXT NULL',
                $type === 'int' => $sqlite ? 'INTEGER NULL' : 'BIGINT NULL',
                $type === 'n' => $sqlite ? 'INTEGER NOT NULL DEFAULT 0' : 'BIGINT NOT NULL DEFAULT 0',
                str_starts_with($type, 's:') => ($sqlite ? 'TEXT' : 'VARCHAR(' . (int) substr($type, 2) . ')') . ' NULL',
                default => throw new \LogicException('Unknown column type ' . $type),
            };
        }
        $table = $db->table($name);
        $out = ['CREATE TABLE IF NOT EXISTS ' . $table . ' (' . implode(', ', $cols) . ')' . ($sqlite ? '' : ' ENGINE=InnoDB ' . $collate)];
        foreach (['unique' => 'UNIQUE INDEX', 'index' => 'INDEX'] as $kind => $sql) {
            foreach ($def[$kind] ?? [] as $columns) {
                $index = $kind[0] . 'x_' . implode('_', $columns);
                $out[] = $sqlite
                    ? 'CREATE ' . $sql . ' IF NOT EXISTS ' . $table . '_' . $index . ' ON ' . $table . ' (' . implode(',', $columns) . ')'
                    : 'ALTER TABLE ' . $table . ' ADD ' . $sql . ' ' . $index . ' (' . implode(',', $columns) . ')';
            }
        }
        return $out;
    }
}

final class Migrator
{
    public function __construct(private Db $db, private string $collate = '') {}

    public function version(): int
    {
        try {
            $row = $this->db->one('SELECT v FROM ' . $this->db->table('meta') . ' WHERE k=?', ['schema_version']);
        } catch (\Throwable) {
            return 0;
        }
        return $row === null ? 0 : (int) $row['v'];
    }

    /** Apply pending migrations in order; safe to call repeatedly and concurrently (lock on MariaDB). */
    public function migrate(): int
    {
        $mysql = $this->db->driver() === 'mysql';
        if ($mysql && (int) ($this->db->one("SELECT GET_LOCK('bakata_bcc_migrate', 10) AS l")['l'] ?? 0) !== 1) {
            throw new \RuntimeException('Could not acquire migration lock.');
        }
        try {
            $meta = $this->db->table('meta');
            $this->db->exec('CREATE TABLE IF NOT EXISTS ' . $meta . ' (k VARCHAR(64) NOT NULL PRIMARY KEY, v TEXT NULL)'
                . ($mysql ? ' ENGINE=InnoDB ' . $this->collate : ''));
            $current = $this->version();
            $migrations = [1 => fn() => $this->create(Schema::v1()), 2 => fn() => $this->create(Schema::v2()),
                3 => fn() => $this->create(Schema::v3())];
            foreach ($migrations as $version => $apply) {
                if ($version <= $current) { continue; }
                $apply();
                $this->db->exec($mysql ? 'REPLACE INTO ' . $meta . ' (k,v) VALUES (?,?)' : 'INSERT OR REPLACE INTO ' . $meta . ' (k,v) VALUES (?,?)',
                    ['schema_version', (string) $version]);
                $current = $version;
            }
            return $current;
        } finally {
            if ($mysql) { $this->db->one("SELECT RELEASE_LOCK('bakata_bcc_migrate') AS l"); }
        }
    }

    /** @param array<string,array> $tables */
    private function create(array $tables): void
    {
        $mysql = $this->db->driver() === 'mysql';
        foreach ($tables as $name => $def) {
            $exists = $mysql && $this->db->one('SHOW TABLES LIKE ?', [$this->db->table($name)]) !== null;
            foreach (Schema::ddl($this->db, $name, $def, $this->collate) as $i => $sql) {
                // On MariaDB indexes are added only when the table is created in this run (ALTER ... ADD is not idempotent).
                if ($i > 0 && $mysql && $exists) { continue; }
                $this->db->exec($sql);
            }
        }
    }
}

/** Encrypts phone numbers at rest (needed to reply to phone-only users). Key from HASH_KEY or the WP auth salt. */
final class Vault
{
    private string $key;

    public function __construct(Config $config)
    {
        $material = $config->secret('HASH_KEY') ?? (function_exists('wp_salt') ? wp_salt('auth') : 'bakata-bcc-test-key');
        $this->key = sodium_crypto_generichash('bcc-phone-v1|' . $material, '', SODIUM_CRYPTO_SECRETBOX_KEYBYTES);
    }

    public function seal(string $plain): string
    {
        $nonce = random_bytes(SODIUM_CRYPTO_SECRETBOX_NONCEBYTES);
        return 'v1:' . base64_encode($nonce . sodium_crypto_secretbox($plain, $nonce, $this->key));
    }

    public function open(?string $sealed): ?string
    {
        if ($sealed === null || !str_starts_with($sealed, 'v1:')) { return null; }
        $raw = base64_decode(substr($sealed, 3), true);
        if ($raw === false || strlen($raw) <= SODIUM_CRYPTO_SECRETBOX_NONCEBYTES) { return null; }
        $plain = sodium_crypto_secretbox_open(substr($raw, SODIUM_CRYPTO_SECRETBOX_NONCEBYTES),
            substr($raw, 0, SODIUM_CRYPTO_SECRETBOX_NONCEBYTES), $this->key);
        return $plain === false ? null : $plain;
    }
}

/**
 * Repository for BCC data. All writes are idempotent where Meta or WordPress may repeat an event:
 * inbox (event_key), messages (wamid), outbox (intent_key), order events (dedupe_key).
 */
final class Store
{
    public const MAX_ATTEMPTS = 5;
    public const LOCK_SECONDS = 120;
    private const PII_KEYS = ['phone', 'to', 'wa_id', 'body', 'text', 'name', 'address', 'email', 'caption'];

    private Vault $vault;

    public function __construct(public readonly Db $db, public readonly Clock $clock, public readonly Config $config)
    {
        $this->vault = new Vault($config);
    }

    private function t(string $name): string { return $this->db->table($name); }
    private function now(): int { return $this->clock->now(); }

    public static function json(mixed $value): string
    {
        return json_encode($value, JSON_THROW_ON_ERROR | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    }

    /** @return array<string,mixed> */
    public static function decode(?string $json): array
    {
        $value = $json === null || $json === '' ? [] : json_decode($json, true);
        return is_array($value) ? $value : [];
    }

    public static function backoff(int $attempts): int
    {
        return min(3600, 60 * (2 ** max(0, $attempts - 1)));
    }

    // ---------- contacts and conversations ----------

    /** Find or create the contact for a BSUID and/or phone; links both identifiers when they appear together. */
    public function contact(?string $bsuid, ?string $phone, ?string $name = null, ?string $username = null): array
    {
        $bsuid = $bsuid !== null && Phone::isBsuid($bsuid) ? $bsuid : null;
        $phone = $phone !== null && preg_match('/\A\d{8,15}\z/', $phone) === 1 ? $phone : null;
        if ($bsuid === null && $phone === null) {
            throw new \InvalidArgumentException('Contact needs a BSUID or phone.');
        }
        $hash = $phone !== null ? $this->config->phoneHash($phone) : null;
        return $this->db->transaction(function () use ($bsuid, $phone, $hash, $name, $username): array {
            $row = null;
            if ($bsuid !== null) { $row = $this->db->one('SELECT * FROM ' . $this->t('contacts') . ' WHERE bsuid=?', [$bsuid]); }
            if ($row === null && $hash !== null) { $row = $this->db->one('SELECT * FROM ' . $this->t('contacts') . ' WHERE phone_hash=?', [$hash]); }
            $now = $this->now();
            if ($row === null) {
                $id = $this->db->insert('contacts', ['bsuid' => $bsuid, 'phone_hash' => $hash,
                    'phone_enc' => $phone !== null ? $this->vault->seal($phone) : null, 'phone_last4' => $phone !== null ? Phone::last4($phone) : null,
                    'name' => $name, 'username' => $username, 'created_at' => $now, 'updated_at' => $now], true);
                $row = $id > 0 ? $this->db->one('SELECT * FROM ' . $this->t('contacts') . ' WHERE id=?', [$id])
                    : $this->db->one('SELECT * FROM ' . $this->t('contacts') . ' WHERE bsuid=? OR phone_hash=?', [$bsuid ?? '', $hash ?? '']);
                return $row ?? throw new \RuntimeException('Contact not persisted.');
            }
            $set = [];
            if ($bsuid !== null && $row['bsuid'] === null) { $set['bsuid'] = $bsuid; }
            if ($hash !== null && $row['phone_hash'] === null
                && $this->db->one('SELECT id FROM ' . $this->t('contacts') . ' WHERE phone_hash=?', [$hash]) === null) {
                $set += ['phone_hash' => $hash, 'phone_enc' => $this->vault->seal((string) $phone), 'phone_last4' => Phone::last4((string) $phone)];
            }
            if ($name !== null && $name !== $row['name']) { $set['name'] = $name; }
            if ($username !== null && $username !== $row['username']) { $set['username'] = $username; }
            if ($set !== []) {
                $set['updated_at'] = $now;
                $this->db->update('contacts', $set, ['id' => (int) $row['id']]);
                $row = array_merge($row, $set);
            }
            return $row;
        });
    }

    public function contactById(int $id): ?array
    {
        return $this->db->one('SELECT * FROM ' . $this->t('contacts') . ' WHERE id=?', [$id]);
    }

    public function contactByPhone(string $phone): ?array
    {
        return $this->db->one('SELECT * FROM ' . $this->t('contacts') . ' WHERE phone_hash=?', [$this->config->phoneHash($phone)]);
    }

    /** Seals a phone for short-lived internal queues (inbox) so no plaintext number is persisted there. */
    public function sealPhone(string $phone): string
    {
        return $this->vault->seal($phone);
    }

    /** Opens a value produced by sealPhone(); null when absent or unreadable. */
    public function openSealedPhone(?string $sealed): ?string
    {
        return $this->vault->open($sealed);
    }

    /** Decrypted phone for sending only; never render or log it. */
    public function phoneOf(array $contact): ?string
    {
        return $this->vault->open($contact['phone_enc'] ?? null);
    }

    /** The single open conversation of a contact, created atomically (unique open_key). */
    public function conversation(int $contactId): array
    {
        $now = $this->now();
        $this->db->insert('conversations', ['contact_id' => $contactId, 'open_key' => $contactId, 'status' => 'open', 'mode' => 'ai',
            'last_message_at' => $now, 'created_at' => $now, 'updated_at' => $now], true);
        return $this->db->one('SELECT * FROM ' . $this->t('conversations') . ' WHERE open_key=?', [$contactId])
            ?? throw new \RuntimeException('Conversation not persisted.');
    }

    public function conversationById(int $id): ?array
    {
        return $this->db->one('SELECT * FROM ' . $this->t('conversations') . ' WHERE id=?', [$id]);
    }

    public function closeConversation(int $id, string $actor): void
    {
        $this->db->exec('UPDATE ' . $this->t('conversations') . ' SET status=?, open_key=NULL, updated_at=? WHERE id=?', ['closed', $this->now(), $id]);
        $this->audit($actor, 'conversation.close', 'conversation', (string) $id);
    }

    public function setMode(int $conversationId, string $mode, ?int $assignee, string $actor): void
    {
        if (!in_array($mode, ['ai', 'human', 'paused'], true)) {
            throw new \InvalidArgumentException('Invalid conversation mode.');
        }
        $this->resetCounter('loop:' . $conversationId); // whoever changes it takes over from the loop guard
        if ($mode === 'ai') { $this->resetCounter('phone:' . $conversationId); }
        $this->db->update('conversations', ['mode' => $mode, 'assigned_to' => $assignee, 'updated_at' => $this->now()], ['id' => $conversationId]);
        $this->audit($actor, 'conversation.mode', 'conversation', (string) $conversationId, ['mode' => $mode, 'assigned_to' => $assignee]);
    }

    /** Store a message; returns 0 when the wamid was already recorded (duplicate delivery). */
    public function addMessage(array $conversation, string $direction, string $type, ?string $body, string $author,
                               ?string $wamid = null, ?array $media = null, ?int $outboxId = null, string $status = 'received', ?int $receivedAt = null): int
    {
        $now = $this->now();
        $id = $this->db->insert('messages', ['conversation_id' => (int) $conversation['id'], 'contact_id' => (int) $conversation['contact_id'],
            'direction' => $direction, 'wamid' => $wamid, 'type' => $type, 'body' => $body, 'media' => $media === null ? null : self::json($media),
            'status' => $status, 'author' => $author, 'outbox_id' => $outboxId, 'created_at' => $now, 'updated_at' => $now], $wamid !== null);
        if ($id > 0) {
            $preview = $body === null ? '[' . $type . ']' : mb_substr(preg_replace('/\s+/', ' ', $body) ?? '', 0, 150);
            $this->db->exec('UPDATE ' . $this->t('conversations') . ' SET last_message_at=?, last_preview=?, updated_at=?'
                . ($direction === 'in' ? ', unread=unread+1' : '') . ' WHERE id=?', [$now, $preview, $now, (int) $conversation['id']]);
            if ($direction === 'in') {
                // The 24h service window starts when the customer wrote, not when we processed it, and never moves back.
                $at = $receivedAt !== null && $receivedAt > 0 ? min($receivedAt, $now) : $now;
                $this->db->exec('UPDATE ' . $this->t('contacts') . ' SET last_inbound_at=?, updated_at=? WHERE id=? AND (last_inbound_at IS NULL OR last_inbound_at<?)',
                    [$at, $now, (int) $conversation['contact_id'], $at]);
            }
        }
        return $id;
    }

    /** Notes the file of a received message so the worker copies it. Without a usable Meta id there is nothing to copy. */
    public function queueMedia(int $messageId, int $contactId, string $type, mixed $media): void
    {
        $mediaId = is_array($media) ? (string) ($media['id'] ?? '') : '';
        if (!in_array($type, ['image', 'audio', 'video', 'document', 'sticker'], true) || preg_match('/\A\d{5,30}\z/', $mediaId) !== 1) {
            return;
        }
        $now = $this->now();
        $this->db->insert('media_files', ['message_id' => $messageId, 'contact_id' => $contactId, 'file' => bin2hex(random_bytes(16)),
            'mime' => mb_substr((string) ($media['mime_type'] ?? ''), 0, 100), 'status' => 'pending', 'next_attempt_at' => $now,
            'created_at' => $now, 'updated_at' => $now], true);
    }

    /**
     * Forgets the content of a message deleted in the app. Its file row stays as `revoked`: nothing serves or downloads
     * it, and MediaLibrary::purgeRevoked removes the file, then the row, once this is committed.
     */
    public function revokeMessage(array $message): void
    {
        $id = (int) $message['id'];
        $this->db->update('media_files', ['status' => 'revoked', 'updated_at' => $this->now()], ['message_id' => $id]);
        $this->db->update('messages', ['type' => 'revoked', 'body' => null, 'media' => null, 'updated_at' => $this->now()], ['id' => $id]);
        $this->repreview($message, 'Se eliminó este mensaje');
    }

    /**
     * Remembers a deletion whose original has not arrived: only a hash of each recipient identifier and the message id.
     *
     * @param list<?string> $recipients BSUID and/or phone hash
     */
    public function rememberRevoked(array $recipients, string $wamid): void
    {
        foreach (array_filter($recipients) as $recipient) {
            $this->bump(self::revokedKey((string) $recipient, $wamid), MediaLibrary::MAX_AGE);
        }
    }

    /** @param list<?string> $recipients */
    public function wasRevoked(array $recipients, string $wamid): bool
    {
        foreach (array_filter($recipients) as $recipient) {
            if ($this->counter(self::revokedKey((string) $recipient, $wamid)) > 0) {
                return true;
            }
        }
        return false;
    }

    private static function revokedKey(string $recipient, string $wamid): string
    {
        return 'revoked:' . hash('sha256', $recipient . '|' . $wamid);
    }

    // ---------- chats taken from the phone ----------

    /**
     * Someone wrote from the phone: until the chat is returned to the AI, automations do not act on it. What was already
     * scheduled stays marked (order notices included), and what was queued and not yet sent is cancelled.
     */
    public function holdForPhone(array $conversation): void
    {
        $key = 'phone:' . (int) $conversation['id'];
        // Never expires: only returning the chat to the AI (setMode) removes it.
        $this->db->insert('counters', ['k' => $key, 'n' => 1, 'expires_at' => PHP_INT_MAX], true);
        $contact = (int) $conversation['contact_id'];
        foreach ($this->db->all('SELECT id,context FROM ' . $this->t('workflow_runs') . ' WHERE contact_id=? AND status IN (?,?,?)',
            [$contact, 'queued', 'running', 'waiting']) as $run) {
            $this->db->update('workflow_runs', ['context' => self::json(['phone_held' => true] + self::decode($run['context']))], ['id' => (int) $run['id']]);
        }
        $this->db->exec('UPDATE ' . $this->t('outbox') . ' SET status=?, error=?, updated_at=? WHERE contact_id=? AND source IN (?,?) AND status IN (?,?)',
            ['cancelled', 'phone_took_chat', $this->now(), $contact, 'agent', 'workflow', 'queued', 'retry']);
    }

    /** True while the open chat of the contact is held because of the phone. */
    public function heldByPhone(int $contactId): bool
    {
        $open = $this->db->one('SELECT id FROM ' . $this->t('conversations') . ' WHERE open_key=?', [$contactId]);
        return $open !== null && $this->counter('phone:' . (int) $open['id']) > 0;
    }

    /** New text or caption of a message edited in the app. A deleted message and an older edit change nothing. */
    public function editMessage(array $message, ?string $body, int $at): void
    {
        $media = self::decode($message['media'] ?? null);
        if ($message['type'] === 'revoked' || ($message['type'] === 'text' && $body === null) || (int) ($media['edited'] ?? 0) > $at) {
            return;
        }
        $media['edited'] = max(1, $at);
        $this->db->update('messages', ['body' => $body, 'media' => self::json($media), 'updated_at' => $this->now()], ['id' => (int) $message['id']]);
        $this->repreview($message, $body === null ? '[' . $message['type'] . ']' : mb_substr((string) preg_replace('/\s+/', ' ', $body), 0, 150));
    }

    /** The chat keeps no old words as its preview (and search text) when its last message changes. */
    private function repreview(array $message, string $preview): void
    {
        $this->db->exec('UPDATE ' . $this->t('conversations') . ' SET last_preview=?, updated_at=? WHERE id=? AND NOT EXISTS(SELECT 1 FROM '
            . $this->t('messages') . ' WHERE conversation_id=? AND id>?)',
            [$preview, $this->now(), (int) $message['conversation_id'], (int) $message['conversation_id'], (int) $message['id']]);
    }

    /** @return list<array<string,mixed>> */
    public function history(int $conversationId, int $limit = 50, int $beforeId = PHP_INT_MAX): array
    {
        $rows = $this->db->all('SELECT * FROM ' . $this->t('messages') . ' WHERE conversation_id=? AND id<? ORDER BY id DESC LIMIT '
            . max(1, min(200, $limit)), [$conversationId, $beforeId]);
        return array_reverse($rows);
    }

    // ---------- inbox: persistent queue of verified webhook events ----------

    /** Atomic receipt: true only the first time an event key is seen. Payload must already be redacted. */
    public function receive(array $event): bool
    {
        $now = $this->now();
        return $this->db->insert('inbox', ['event_key' => mb_substr((string) $event['key'], 0, 191), 'kind' => (string) $event['kind'],
            'payload' => self::json($event), 'status' => 'pending', 'next_attempt_at' => $now, 'created_at' => $now, 'updated_at' => $now], true) > 0;
    }

    /** Claim due jobs from a queue table; expired locks are reclaimed (crash recovery). @return list<array<string,mixed>> */
    public function claim(string $queue, int $limit = 20): array
    {
        if (!in_array($queue, ['inbox', 'outbox'], true)) {
            throw new \InvalidArgumentException('Unknown queue.');
        }
        $now = $this->now();
        $status = $queue === 'inbox' ? ['pending', 'processing'] : ['queued', 'retry'];
        $rows = $this->db->all('SELECT id FROM ' . $this->t($queue) . ' WHERE status IN (?,?) AND next_attempt_at<=? AND locked_until<=? ORDER BY ' . ($queue === 'outbox' ? "CASE WHEN source='campaign' THEN 1 ELSE 0 END," : '') . 'id LIMIT '
            . max(1, min(100, $limit)), [$status[0], $status[1], $now, $now]);
        $claimed = [];
        foreach ($rows as $row) {
            $token = bin2hex(random_bytes(16));
            $next = $queue === 'inbox' ? 'processing' : 'sending';
            $ok = $this->db->exec('UPDATE ' . $this->t($queue) . ' SET status=?, lock_token=?, locked_until=?, attempts=attempts+1, updated_at=? '
                . 'WHERE id=? AND locked_until<=? AND status IN (?,?)', [$next, $token, $now + self::LOCK_SECONDS, $now, (int) $row['id'], $now, $status[0], $status[1]]);
            if ($ok === 1) {
                $claimed[] = $this->db->one('SELECT * FROM ' . $this->t($queue) . ' WHERE id=?', [(int) $row['id']]);
            }
        }
        return $claimed;
    }

    public function inboxDone(array $job): void
    {
        $this->db->exec('UPDATE ' . $this->t('inbox') . ' SET status=?, locked_until=0, error=NULL, updated_at=? WHERE id=? AND lock_token=?',
            ['done', $this->now(), (int) $job['id'], $job['lock_token']]);
    }

    public function inboxFail(array $job, string $error): void
    {
        $attempts = (int) $job['attempts'];
        $dead = $attempts >= self::MAX_ATTEMPTS;
        $this->db->exec('UPDATE ' . $this->t('inbox') . ' SET status=?, locked_until=0, next_attempt_at=?, error=?, updated_at=? WHERE id=? AND lock_token=?',
            [$dead ? 'dead' : 'pending', $this->now() + self::backoff($attempts), mb_substr($error, 0, 255), $this->now(), (int) $job['id'], $job['lock_token']]);
        if ($dead) { $this->audit('system', 'inbox.dead', 'inbox', (string) $job['id'], ['error' => mb_substr($error, 0, 120)]); }
    }

    /** Keeps an edit whose original has not arrived. It is not retried; erasure and retention remove it like any receipt. */
    public function inboxAwaitOriginal(array $job): void
    {
        $this->db->exec('UPDATE ' . $this->t('inbox') . ' SET status=?, locked_until=0, error=NULL, updated_at=? WHERE id=? AND lock_token=?',
            ['awaiting', $this->now(), (int) $job['id'], $job['lock_token']]);
    }

    /** @return array<int,array<string,mixed>> waiting edits of one message, by inbox row id */
    public function waitingEdits(string $wamid): array
    {
        $edits = [];
        foreach ($this->db->all('SELECT id,payload FROM ' . $this->t('inbox') . ' WHERE status=? AND kind=?', ['awaiting', 'echo_edit']) as $row) {
            $event = self::decode($row['payload']);
            if (($event['original'] ?? null) === $wamid) { $edits[(int) $row['id']] = $event; }
        }
        return $edits;
    }

    public function editApplied(int $inboxId): void
    {
        $this->db->exec('UPDATE ' . $this->t('inbox') . ' SET status=?, updated_at=? WHERE id=?', ['done', $this->now(), $inboxId]);
    }

    /** Re-queue an inbox processing job whose worker died; it is reclaimed by claim() after the lock expires. */
    public function recover(): array
    {
        $now = $this->now();
        // A send whose lock expired may or may not have reached Meta: mark ambiguous instead of resending.
        $ambiguous = $this->db->exec('UPDATE ' . $this->t('outbox') . ' SET status=?, error=?, updated_at=? WHERE status=? AND locked_until<?',
            ['ambiguous', 'worker interrupted during send', $now, 'sending', $now]);
        $stuck = $this->db->exec('UPDATE ' . $this->t('inbox') . ' SET status=?, updated_at=? WHERE status=? AND locked_until<?',
            ['pending', $now, 'processing', $now]);
        if ($ambiguous > 0) { $this->audit('system', 'outbox.ambiguous', 'outbox', '*', ['count' => $ambiguous]); }
        return ['ambiguous' => $ambiguous, 'requeued' => $stuck];
    }

    // ---------- outbox: idempotent outbound intents ----------

    /** Enqueue once per intent key; returns the outbox id (existing one on repeat). */
    public function enqueue(string $intentKey, int $contactId, string $purpose, string $kind, array $payload, string $source,
                            ?int $orderId = null, ?int $conversationId = null, string $status = 'queued', int $notBefore = 0): array
    {
        if (preg_match('/\A[A-Za-z0-9._:-]{1,191}\z/', $intentKey) !== 1 || !in_array($purpose, ['utility', 'marketing', 'service', 'authentication'], true)
            || !in_array($kind, ['text', 'template', 'buttons', 'image', 'video'], true)) {
            throw new \InvalidArgumentException('Invalid outbound intent.');
        }
        // Meta only delivers business-initiated marketing/authentication messages as approved templates.
        if (in_array($purpose, ['marketing', 'authentication'], true) && $kind !== 'template') {
            throw new \InvalidArgumentException('Marketing and authentication messages must be templates.');
        }
        $now = $this->now();
        $id = $this->db->insert('outbox', ['intent_key' => $intentKey, 'contact_id' => $contactId, 'conversation_id' => $conversationId,
            'purpose' => $purpose, 'kind' => $kind, 'payload' => self::json($payload), 'source' => $source, 'order_id' => $orderId,
            'status' => $status, 'next_attempt_at' => max($now, $notBefore), 'created_at' => $now, 'updated_at' => $now], true);
        $row = $this->db->one('SELECT * FROM ' . $this->t('outbox') . ' WHERE intent_key=?', [$intentKey]);
        return ($row ?? []) + ['created' => $id > 0];
    }

    public function outbox(int $id): ?array
    {
        return $this->db->one('SELECT * FROM ' . $this->t('outbox') . ' WHERE id=?', [$id]);
    }

    /** Update an outbox row while holding its lock; returns false if the lock was lost. */
    public function settle(array $job, array $set): bool
    {
        $set['updated_at'] = $this->now();
        $set['locked_until'] = 0;
        // One statement, fenced by the exact lock token: a delivery webhook or an operator resolution may land
        // meanwhile, so a worker outcome only becomes the status while the row is still in flight; every
        // column (status included) is untouched once another owner holds the row.
        $newStatus = $set['status'] ?? null;
        unset($set['status']);
        $assign = implode(',', array_map(static fn($c) => $c . '=?', array_keys($set)));
        $params = array_values($set);
        if ($newStatus !== null) {
            $assign .= ',status=CASE WHEN status IN (?,?) THEN ? ELSE status END';
            array_push($params, 'sending', 'ambiguous', $newStatus);
        }
        return $this->db->exec('UPDATE ' . $this->t('outbox') . ' SET ' . $assign . ' WHERE id=? AND lock_token=?',
            [...$params, (int) $job['id'], $job['lock_token']]) === 1;
    }

    /**
     * Runs $fn in one transaction that holds the claimed inbox row (FOR UPDATE on MySQL). Returns false, without
     * running $fn, when the row is gone (erased) or no longer ours. An erasure and the effects of $fn are serialized.
     */
    public function withInboxLock(array $job, callable $fn): bool
    {
        return (bool) $this->db->transaction(function () use ($job, $fn): bool {
            $sql = 'SELECT id FROM ' . $this->t('inbox') . ' WHERE id=? AND lock_token=?' . ($this->db->driver() === 'sqlite' ? '' : ' FOR UPDATE');
            if ($this->db->one($sql, [(int) $job['id'], $job['lock_token']]) === null) { return false; }
            $fn();
            return true;
        });
    }

    /** Owner-fenced extension of a lease this token still holds; false once it was lost to another owner. */
    public function renewLease(string $key, int $token, int $ttl): bool
    {
        $now = $this->now();
        $this->db->exec('UPDATE ' . $this->t('counters') . ' SET expires_at=? WHERE k=? AND n=? AND expires_at>?', [$now + $ttl, $key, $token, $now]);
        $row = $this->db->one('SELECT n,expires_at FROM ' . $this->t('counters') . ' WHERE k=?', [$key]);
        // Judged against the clock after both round trips: a slow database must not make an expired lease look held.
        return $row !== null && (int) $row['n'] === $token && (int) $row['expires_at'] > $this->now();
    }

    /** True while the claimed inbox row still exists (an erasure deletes it) with the same lock token. */
    public function inboxHolds(array $job): bool
    {
        return $this->db->one('SELECT id FROM ' . $this->t('inbox') . ' WHERE id=? AND lock_token=?', [(int) $job['id'], $job['lock_token']]) !== null;
    }

    /**
     * Atomically takes one slot of a windowed cap. Returns the window generation (to hand back to releaseSlot)
     * or null when the cap is full. Never produces a negative or over-cap count.
     */
    public function reserveSlot(string $key, int $window, int $cap): ?int
    {
        $now = $this->now();
        return $this->db->transaction(function () use ($key, $window, $cap, $now): ?int {
            $t = $this->t('counters');
            $this->db->exec('UPDATE ' . $t . ' SET n=0, expires_at=? WHERE k=? AND expires_at<=?', [$now + $window, $key, $now]);
            $this->db->insert('counters', ['k' => $key, 'n' => 0, 'expires_at' => $now + $window], true);
            if ($this->db->exec('UPDATE ' . $t . ' SET n=n+1 WHERE k=? AND n<?', [$key, $cap]) !== 1) {
                return null;
            }
            return (int) ($this->db->one('SELECT expires_at FROM ' . $t . ' WHERE k=?', [$key])['expires_at'] ?? 0);
        });
    }

    /** Gives a slot back only inside the window it was taken from; a rolled-over window is left alone. */
    public function releaseSlot(string $key, int $generation): void
    {
        $this->db->exec('UPDATE ' . $this->t('counters') . ' SET n=n-1 WHERE k=? AND expires_at=? AND n>0', [$key, $generation]);
    }

    /**
     * Extends and re-checks ownership of a claimed outbox row right before the network call. False means the
     * claim was lost (recovered as ambiguous, resolved or re-claimed under a new token): the caller must not send.
     * A claim whose lock merely lapsed but was not yet recovered is still ours (nobody else can claim a 'sending' row).
     */
    public function renewClaim(array $job): bool
    {
        $this->db->exec('UPDATE ' . $this->t('outbox') . ' SET locked_until=? WHERE id=? AND lock_token=? AND status=?',
            [$this->now() + self::LOCK_SECONDS, (int) $job['id'], $job['lock_token'], 'sending']);
        $row = $this->db->one('SELECT lock_token,status,locked_until FROM ' . $this->t('outbox') . ' WHERE id=?', [(int) $job['id']]);
        return $row !== null && $row['status'] === 'sending' && hash_equals((string) $job['lock_token'], (string) $row['lock_token'])
            && (int) $row['locked_until'] > $this->now();
    }

    /** Owner-fenced lease on the counters table. Returns the owner token, or null while another owner holds it. */
    public function acquireLease(string $key, int $ttl): ?int
    {
        $now = $this->now();
        $token = random_int(1, 2147483647);
        $won = $this->db->exec('UPDATE ' . $this->t('counters') . ' SET n=?, expires_at=? WHERE k=? AND expires_at<=?', [$token, $now + $ttl, $key, $now]) === 1
            || $this->db->insert('counters', ['k' => $key, 'n' => $token, 'expires_at' => $now + $ttl], true) > 0;
        return $won ? $token : null;
    }

    /** Releases only the lease this token still owns; a stale owner cannot free its successor's lease. */
    public function releaseLease(string $key, int $token): void
    {
        $this->db->exec('DELETE FROM ' . $this->t('counters') . ' WHERE k=? AND n=?', [$key, $token]);
    }

    /** Inserts a template or refreshes every non-key column of an existing (name, language) row. */
    public function upsertTemplate(array $row): void
    {
        $this->db->update('templates', array_diff_key($row, ['name' => 1, 'language' => 1]), ['name' => $row['name'], 'language' => $row['language']]);
        $this->db->insert('templates', $row, true);
    }

    /** Outbox rows whose send outcome is unknown, oldest first; payloads are never exposed. @return list<array<string,mixed>> */
    public function ambiguousOutbox(int $limit = 50): array
    {
        return $this->db->all('SELECT id,contact_id,conversation_id,purpose,kind,error,created_at,updated_at FROM ' . $this->t('outbox')
            . ' WHERE status=? ORDER BY id LIMIT ' . max(1, min(200, $limit)), ['ambiguous']);
    }

    /** Apply a template_status webhook to an already synced template; unknown templates are ignored. */
    public function applyTemplateStatus(array $event): bool
    {
        $status = strtoupper(mb_substr((string) ($event['status'] ?? ''), 0, 20));
        if ($status === '' || !isset($event['name'], $event['language'])) { return false; }
        $reason = ($event['reason'] ?? null) === null ? '' : mb_substr((string) $event['reason'], 0, 200);
        return $this->db->exec('UPDATE ' . $this->t('templates') . ' SET status=?, reason=?, synced_at=? WHERE name=? AND language=?',
            [$status, $reason, $this->now(), mb_substr((string) $event['name'], 0, 128), mb_substr((string) $event['language'], 0, 10)]) > 0;
    }

    /** Apply a delivery status webhook; states only move forward (sent < delivered < read; failed is terminal). */
    public function applyStatus(array $event): ?array
    {
        $row = null;
        // The id names the row, the suffix names the attempt: only a receipt carrying the current attempt token is
        // attributed by row id. Anything else (older attempts, bare ids) falls back to the exact wamid.
        if (is_string($event['opaque'] ?? null) && preg_match('/\Aoutbox:(\d+):([a-f0-9]{12})\z/', $event['opaque'], $m) === 1) {
            $row = $this->outbox((int) $m[1]);
            if ($row !== null && $row['wamid'] !== null && $row['wamid'] !== $event['wamid']) { $row = null; }
            if ($row !== null && !hash_equals(substr((string) $row['lock_token'], 0, 12), $m[2])) { $row = null; }
        }
        $row ??= $this->db->one('SELECT * FROM ' . $this->t('outbox') . ' WHERE wamid=?', [$event['wamid']]);
        if ($row === null) { return null; }
        $rank = ['queued' => 0, 'retry' => 0, 'sending' => 1, 'ambiguous' => 1, 'sent' => 2, 'delivered' => 3, 'read' => 4, 'played' => 4, 'failed' => 5];
        $set = ['updated_at' => $this->now()];
        if (($rank[$event['status']] ?? 0) > ($rank[$row['status']] ?? 0) && !in_array($row['status'], ['failed', 'blocked', 'cancelled', 'simulated'], true)) {
            $set['status'] = $event['status'];
        }
        if ($row['wamid'] === null) { $set['wamid'] = $event['wamid']; }
        if ($event['status'] === 'failed') { $set['error_code'] = (int) ($event['errors'][0]['code'] ?? 0); $set['error'] = (string) ($event['errors'][0]['title'] ?? 'failed'); }
        if (($event['pricing_category'] ?? null) !== null && $row['pricing_category'] === null) {
            $set['pricing_category'] = $event['pricing_category'];
            $set['cost_minor'] = (int) ($this->config->get('price_' . $event['pricing_category'] . '_minor') ?? 0);
        }
        // Atomic with the read above: if the row changed owner meanwhile (resend claimed by a successor) nothing is written.
        $sql = 'UPDATE ' . $this->t('outbox') . ' SET ' . implode(',', array_map(static fn($c) => $c . '=?', array_keys($set))) . ' WHERE id=?';
        $params = [...array_values($set), (int) $row['id']];
        if ((string) ($row['lock_token'] ?? '') !== '') { $sql .= ' AND lock_token=?'; $params[] = $row['lock_token']; }
        if ($this->db->exec($sql, $params) === 0) {
            // MySQL counts changed rows, so 0 can also mean "already identical": only a lost attempt token ends the receipt here.
            $stillOurs = (string) ($row['lock_token'] ?? '') === ''
                || $this->db->one('SELECT id FROM ' . $this->t('outbox') . ' WHERE id=? AND lock_token=?', [(int) $row['id'], $row['lock_token']]) !== null;
            if (!$stillOurs) { return null; }
        }
        $this->db->exec('UPDATE ' . $this->t('messages') . ' SET status=?, updated_at=? WHERE outbox_id=?', [$set['status'] ?? $row['status'], $this->now(), (int) $row['id']]);
        return array_merge($row, $set);
    }

    // ---------- audit, counters, order events ----------

    /** Append-only audit trail; personal data keys are dropped from the detail. */
    public function audit(string $actor, string $action, string $type, string $id, array $detail = []): void
    {
        array_walk_recursive($detail, static function (&$v, $k): void {
            if (is_string($k) && in_array(strtolower($k), self::PII_KEYS, true)) { $v = '[redacted]'; }
        });
        $this->db->insert('audit', ['at' => $this->now(), 'actor' => mb_substr($actor, 0, 40), 'action' => mb_substr($action, 0, 64),
            'object_type' => mb_substr($type, 0, 32), 'object_id' => mb_substr($id, 0, 64), 'detail' => $detail === [] ? null : self::json($detail)]);
    }

    /** Atomic windowed counter (rate limits, budgets, circuit breaker). Returns the new value. */
    public function bump(string $key, int $window, int $by = 1): int
    {
        $now = $this->now();
        return (int) $this->db->transaction(function () use ($key, $window, $by, $now): int {
            $this->db->exec('UPDATE ' . $this->t('counters') . ' SET n=0, expires_at=? WHERE k=? AND expires_at<=?', [$now + $window, $key, $now]);
            if ($this->db->exec('UPDATE ' . $this->t('counters') . ' SET n=n+? WHERE k=?', [$by, $key]) === 0) {
                if ($this->db->insert('counters', ['k' => $key, 'n' => $by, 'expires_at' => $now + $window], true) === 0) {
                    $this->db->exec('UPDATE ' . $this->t('counters') . ' SET n=n+? WHERE k=?', [$by, $key]);
                }
            }
            return (int) ($this->db->one('SELECT n FROM ' . $this->t('counters') . ' WHERE k=?', [$key])['n'] ?? 0);
        });
    }

    public function counter(string $key): int
    {
        $row = $this->db->one('SELECT n, expires_at FROM ' . $this->t('counters') . ' WHERE k=?', [$key]);
        return $row === null || (int) $row['expires_at'] <= $this->now() ? 0 : (int) $row['n'];
    }

    public function resetCounter(string $key): void
    {
        $this->db->exec('DELETE FROM ' . $this->t('counters') . ' WHERE k=?', [$key]);
    }

    /** Insert an order event/claim once by dedupe key; false means that key already exists. */
    public function orderEvent(string $dedupeKey, int $orderId, string $kind, ?int $contactId = null, array $detail = []): bool
    {
        return $this->db->insert('order_events', ['dedupe_key' => mb_substr($dedupeKey, 0, 191), 'order_id' => $orderId, 'contact_id' => $contactId,
            'kind' => $kind, 'detail' => $detail === [] ? null : self::json($detail), 'created_at' => $this->now()], true) > 0;
    }

    public function orderEventByDedupeKey(string $dedupeKey): ?array
    {
        $row = $this->db->one('SELECT order_id,contact_id,kind,detail FROM ' . $this->t('order_events')
            . ' WHERE dedupe_key=? LIMIT 1', [mb_substr($dedupeKey, 0, 191)]);
        if ($row !== null) {
            $row['detail'] = self::decode($row['detail'] ?? null);
        }
        return $row;
    }

    /** Complete the in-flight COD claim after its owner verifies the status update. */
    public function completeOrderEvent(string $dedupeKey, int $orderId, string $kind, int $contactId): bool
    {
        return $this->db->exec('UPDATE ' . $this->t('order_events') . ' SET detail=? WHERE dedupe_key=?'
            . ' AND order_id=? AND kind=? AND contact_id=? AND detail=?', [
                self::json(['state' => 'completed']), mb_substr($dedupeKey, 0, 191), $orderId,
                mb_substr($kind, 0, 32), $contactId, self::json(['state' => 'in_progress']),
            ]) === 1;
    }

    /** Release only a known failed, unchanged-order claim so the same request can be retried. */
    public function forgetOrderEvent(string $dedupeKey, int $orderId, string $kind, int $contactId, array $expectedDetail): bool
    {
        return $this->db->exec('DELETE FROM ' . $this->t('order_events') . ' WHERE dedupe_key=?'
            . ' AND order_id=? AND kind=? AND contact_id=? AND detail=?', [
                mb_substr($dedupeKey, 0, 191), $orderId, mb_substr($kind, 0, 32),
                $contactId, self::json($expectedDetail),
            ]) === 1;
    }

    /** @return list<array<string,mixed>> */
    public function orderEvents(int $orderId): array
    {
        return $this->db->all('SELECT * FROM ' . $this->t('order_events') . ' WHERE order_id=? ORDER BY id', [$orderId]);
    }

    public function meta(string $key, ?string $value = null): ?string
    {
        $table = $this->t('meta');
        if ($value !== null) {
            $this->db->exec(($this->db->driver() === 'sqlite' ? 'INSERT OR REPLACE' : 'REPLACE') . ' INTO ' . $table . ' (k,v) VALUES (?,?)', [$key, $value]);
            return $value;
        }
        $row = $this->db->one('SELECT v FROM ' . $table . ' WHERE k=?', [$key]);
        return $row === null ? null : (string) $row['v'];
    }
}

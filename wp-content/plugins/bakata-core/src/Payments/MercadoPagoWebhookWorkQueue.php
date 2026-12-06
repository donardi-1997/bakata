<?php
declare(strict_types=1);

namespace Bakata\Core\Payments;

use DateTimeImmutable;
use InvalidArgumentException;
use RuntimeException;

enum MercadoPagoWebhookEnqueueResult: string
{
    case Queued = 'queued';
    case Duplicate = 'duplicate';
}

final readonly class MercadoPagoWebhookWorkItem
{
    public function __construct(
        public string $deliveryKey,
        public string $paymentId,
        public int $attempt,
        public string $leaseToken,
    ) {
        if (!preg_match('/\A[a-f0-9]{64}\z/D', $deliveryKey)
            || !preg_match('/\A[0-9]{1,32}\z/D', $paymentId)
            || $attempt < 1
            || !preg_match('/\A[a-f0-9]{32}\z/D', $leaseToken)) {
            throw new InvalidArgumentException('Invalid Mercado Pago webhook work item.');
        }
    }
}

interface MercadoPagoWebhookWorkQueue
{
    public function enqueue(
        string $paymentId,
        string $requestId,
        DateTimeImmutable $now,
    ): MercadoPagoWebhookEnqueueResult;

    /** @return list<MercadoPagoWebhookWorkItem> */
    public function claimDue(DateTimeImmutable $now, int $limit): array;

    public function complete(MercadoPagoWebhookWorkItem $item, DateTimeImmutable $now): bool;

    /** Returns the next retry epoch, or 0 when the item is terminal. */
    public function defer(
        MercadoPagoWebhookWorkItem $item,
        DateTimeImmutable $now,
        string $reasonCode,
        bool $retryable,
    ): int;
}

/**
 * Durable delivery inbox. It stores only the payment resource ID, one-way
 * delivery/fingerprint hashes and bounded processing metadata; never the body,
 * signature, secret, customer data or raw request ID.
 */
final class WpMercadoPagoWebhookWorkQueue implements MercadoPagoWebhookWorkQueue
{
    public const MAX_ATTEMPTS = 5;
    private const RETRY_DELAYS = [30, 120, 600, 1800];
    private string $table;

    public function __construct(
        private readonly \wpdb $db,
        private readonly string $scope,
    ) {
        if (!preg_match('/\A[a-zA-Z0-9._:-]{1,128}\z/D', $scope)) {
            throw new InvalidArgumentException('Invalid Mercado Pago queue scope.');
        }
        $this->table = $db->prefix . 'bakata_mp_work_v1';
        if (!preg_match('/\A[a-zA-Z0-9_]{1,64}\z/D', $this->table)) {
            throw new InvalidArgumentException('Invalid Mercado Pago queue table.');
        }
    }

    /** Explicit, non-destructive schema installation. */
    public function install(): void
    {
        $authorized = function_exists('current_user_can') && current_user_can('manage_options');
        $authorized = $authorized || (
            defined('WP_CLI')
            && WP_CLI
            && function_exists('wp_get_environment_type')
            && wp_get_environment_type() === 'staging'
            && function_exists('home_url')
            && wp_parse_url(home_url(), PHP_URL_HOST) === 'qa.bakata.store'
        );
        if (!$authorized) {
            throw new RuntimeException('Webhook queue setup requires an administrator or WP-CLI.');
        }

        $sql = "CREATE TABLE IF NOT EXISTS {$this->table} (
            delivery_key CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
            fingerprint CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
            payment_id VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
            state VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
            attempts TINYINT UNSIGNED NOT NULL DEFAULT 0,
            available_at BIGINT UNSIGNED NOT NULL,
            insertion_token CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
            lease_token CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT '',
            lease_until BIGINT UNSIGNED NOT NULL DEFAULT 0,
            last_error_code VARCHAR(48) CHARACTER SET ascii COLLATE ascii_bin NULL,
            created_at BIGINT UNSIGNED NOT NULL,
            updated_at BIGINT UNSIGNED NOT NULL,
            PRIMARY KEY (delivery_key),
            KEY due_work (state, available_at, lease_until)
        ) ENGINE=InnoDB";
        if ($this->db->query($sql) === false) {
            throw new RuntimeException('Webhook queue schema setup failed.');
        }

        $status = $this->db->get_row(
            $this->db->prepare('SHOW TABLE STATUS WHERE Name = %s', $this->table),
            ARRAY_A,
        );
        $primary = $this->db->get_results(
            "SHOW INDEX FROM {$this->table} WHERE Key_name = 'PRIMARY'",
            ARRAY_A,
        );
        $columns = $this->db->get_col("SHOW COLUMNS FROM {$this->table}", 0);
        $requiredColumns = [
            'delivery_key', 'fingerprint', 'payment_id', 'state', 'attempts',
            'available_at', 'insertion_token', 'lease_token', 'lease_until',
            'last_error_code', 'created_at', 'updated_at',
        ];
        if (!is_array($status)
            || strcasecmp((string) ($status['Engine'] ?? ''), 'InnoDB') !== 0
            || !is_array($primary)
            || count($primary) !== 1
            || ($primary[0]['Column_name'] ?? '') !== 'delivery_key'
            || ($primary[0]['Sub_part'] ?? null) !== null
            || !is_array($columns)
            || array_diff($requiredColumns, $columns) !== []) {
            throw new RuntimeException('Incompatible Mercado Pago webhook queue schema.');
        }
    }

    public function enqueue(
        string $paymentId,
        string $requestId,
        DateTimeImmutable $now,
    ): MercadoPagoWebhookEnqueueResult {
        if (!preg_match('/\A[1-9][0-9]{0,31}\z/D', $paymentId)
            || !preg_match('/\A[A-Za-z0-9._:-]{1,128}\z/D', $requestId)
            || $now->getTimestamp() < 0) {
            throw new InvalidArgumentException('Invalid Mercado Pago webhook delivery identity.');
        }

        $key = $this->digest(['bakata-mp-work-key-v1', $this->scope, $requestId]);
        $fingerprint = $this->digest([
            'bakata-mp-work-v1', $this->scope, $paymentId, $requestId,
        ]);
        $token = bin2hex(random_bytes(16));
        $timestamp = $now->getTimestamp();
        $result = $this->db->query($this->db->prepare(
            "INSERT INTO {$this->table}
                (delivery_key, fingerprint, payment_id, state, attempts, available_at,
                 insertion_token, lease_token, lease_until, last_error_code, created_at, updated_at)
             VALUES (%s, %s, %s, 'queued', 0, %d, %s, '', 0, NULL, %d, %d)
             ON DUPLICATE KEY UPDATE delivery_key = delivery_key",
            $key,
            $fingerprint,
            $paymentId,
            $timestamp,
            $token,
            $timestamp,
            $timestamp,
        ));
        if ($result === false) {
            throw new RuntimeException('Mercado Pago webhook queue write failed.');
        }

        $row = $this->db->get_row($this->db->prepare(
            "SELECT fingerprint, insertion_token FROM {$this->table} WHERE delivery_key = %s",
            $key,
        ), ARRAY_A);
        if (!is_array($row)) {
            throw new RuntimeException('Mercado Pago webhook queue item missing after write.');
        }
        if (!hash_equals((string) $row['fingerprint'], $fingerprint)) {
            throw new RuntimeException('Mercado Pago webhook delivery identity conflict.');
        }

        return hash_equals((string) $row['insertion_token'], $token)
            ? MercadoPagoWebhookEnqueueResult::Queued
            : MercadoPagoWebhookEnqueueResult::Duplicate;
    }

    public function claimDue(DateTimeImmutable $now, int $limit): array
    {
        $timestamp = $now->getTimestamp();
        if ($timestamp < 0 || $limit < 1 || $limit > 25) {
            throw new InvalidArgumentException('Invalid Mercado Pago queue claim bounds.');
        }

        $expired = $this->db->query($this->db->prepare(
            "UPDATE {$this->table}
             SET state = 'dead', lease_token = '', lease_until = 0,
                 last_error_code = 'attempts-exhausted', updated_at = %d
             WHERE state IN ('queued', 'retry', 'processing')
               AND available_at <= %d AND lease_until <= %d AND attempts >= %d",
            $timestamp,
            $timestamp,
            $timestamp,
            self::MAX_ATTEMPTS,
        ));
        if ($expired === false) {
            throw new RuntimeException('Mercado Pago webhook queue expiry check failed.');
        }

        $rows = $this->db->get_results($this->db->prepare(
            "SELECT delivery_key, payment_id
             FROM {$this->table}
             WHERE state IN ('queued', 'retry', 'processing')
               AND available_at <= %d AND lease_until <= %d AND attempts < %d
             ORDER BY available_at ASC, created_at ASC
             LIMIT %d",
            $timestamp,
            $timestamp,
            self::MAX_ATTEMPTS,
            $limit,
        ), ARRAY_A);
        if (!is_array($rows)) {
            throw new RuntimeException('Mercado Pago webhook queue read failed.');
        }

        $items = [];
        foreach ($rows as $row) {
            $key = (string) ($row['delivery_key'] ?? '');
            $paymentId = (string) ($row['payment_id'] ?? '');
            if (!preg_match('/\A[a-f0-9]{64}\z/D', $key)
                || !preg_match('/\A[1-9][0-9]{0,31}\z/D', $paymentId)) {
                continue;
            }
            $lease = bin2hex(random_bytes(16));
            $updated = $this->db->query($this->db->prepare(
                "UPDATE {$this->table}
                 SET state = 'processing', attempts = attempts + 1,
                     lease_token = %s, lease_until = %d, updated_at = %d
                 WHERE delivery_key = %s
                   AND state IN ('queued', 'retry', 'processing')
                   AND available_at <= %d AND lease_until <= %d AND attempts < %d",
                $lease,
                $timestamp + 120,
                $timestamp,
                $key,
                $timestamp,
                $timestamp,
                self::MAX_ATTEMPTS,
            ));
            if ($updated === false) {
                throw new RuntimeException('Mercado Pago webhook queue claim failed.');
            }
            if ($this->db->rows_affected !== 1) {
                continue;
            }
            $items[] = new MercadoPagoWebhookWorkItem(
                $key,
                $paymentId,
                $this->attemptCount($key),
                $lease,
            );
        }
        return $items;
    }

    public function complete(MercadoPagoWebhookWorkItem $item, DateTimeImmutable $now): bool
    {
        return $this->updateLease(
            $item,
            "state = 'completed', lease_token = '', lease_until = 0, available_at = 0,
             last_error_code = NULL, updated_at = %d",
            [$now->getTimestamp()],
        );
    }

    public function defer(
        MercadoPagoWebhookWorkItem $item,
        DateTimeImmutable $now,
        string $reasonCode,
        bool $retryable,
    ): int {
        if (!preg_match('/\A[a-z0-9-]{1,48}\z/D', $reasonCode)) {
            throw new InvalidArgumentException('Invalid sanitized webhook failure code.');
        }
        $timestamp = $now->getTimestamp();
        $retry = $retryable && $item->attempt < self::MAX_ATTEMPTS;
        $state = $retry ? 'retry' : ($retryable ? 'dead' : 'blocked');
        $available = $retry
            ? $timestamp + self::RETRY_DELAYS[min($item->attempt - 1, count(self::RETRY_DELAYS) - 1)]
            : 0;
        $updated = $this->updateLease(
            $item,
            "state = %s, available_at = %d, lease_token = '', lease_until = 0,
             last_error_code = %s, updated_at = %d",
            [$state, $available, $reasonCode, $timestamp],
        );
        return $updated ? $available : 0;
    }

    private function updateLease(
        MercadoPagoWebhookWorkItem $item,
        string $setSql,
        array $values,
    ): bool {
        $setParts = array_merge($values, [$item->deliveryKey, $item->leaseToken]);
        $result = $this->db->query($this->db->prepare(
            "UPDATE {$this->table} SET {$setSql}
             WHERE delivery_key = %s AND state = 'processing' AND lease_token = %s",
            ...$setParts,
        ));
        if ($result === false) {
            throw new RuntimeException('Mercado Pago webhook queue state update failed.');
        }
        return $this->db->rows_affected === 1;
    }

    private function attemptCount(string $key): int
    {
        $value = $this->db->get_var($this->db->prepare(
            "SELECT attempts FROM {$this->table} WHERE delivery_key = %s",
            $key,
        ));
        $attempt = filter_var($value, FILTER_VALIDATE_INT);
        if (!is_int($attempt) || $attempt < 1 || $attempt > self::MAX_ATTEMPTS) {
            throw new RuntimeException('Mercado Pago webhook attempt counter is invalid.');
        }
        return $attempt;
    }

    private function digest(array $values): string
    {
        return hash('sha256', json_encode($values, JSON_THROW_ON_ERROR));
    }
}

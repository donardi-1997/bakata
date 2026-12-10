<?php
declare(strict_types=1);

namespace Bakata\Core\Payments;

/**
 * Serializes Mercado Pago's native account-linking operation.
 *
 * The official plugin writes the PKCE verifier/challenge and the integration
 * id in separate requests/option writes. Two concurrent linking attempts can
 * interleave those writes, leaving an integration id bound to another
 * attempt's verifier. This state machine keeps one generation owner at a time
 * and records an immutable operation per integration id (hashes only).
 *
 * It never creates, replaces or weakens a verifier, challenge, OAuth exchange
 * or identity check. It only accepts or rejects the values produced by the
 * official plugin.
 */
interface MercadoPagoIntegrationOptionStore
{
    /** @return mixed */
    public function get(string $name);

    /** @param mixed $value */
    public function update(string $name, $value): bool;

    public function delete(string $name): bool;
}

final class MercadoPagoIntegrationCorrelation
{
    public const LOCK = '_bakata_mp_integration_lock';
    public const OPERATIONS = '_bakata_mp_integration_operations';
    public const LOCK_TTL = 120;
    public const OPERATION_TTL = 1800;
    public const MAX_OPERATIONS = 10;
    public const STATE_PENDING = 'pending';
    public const STATE_CURRENT = 'current';
    public const STATE_CONSUMED = 'consumed';
    public const STATE_SUPERSEDED = 'superseded';

    public function __construct(
        private readonly MercadoPagoIntegrationOptionStore $options,
        private readonly int $lockTtl = self::LOCK_TTL,
        private readonly int $operationTtl = self::OPERATION_TTL,
        private readonly int $maxOperations = self::MAX_OPERATIONS,
    ) {
    }

    public function beginGeneration(string $owner, int $now): bool
    {
        $lock = $this->lock();
        if (is_array($lock)
            && ($lock['owner'] ?? '') !== $owner
            && (int) ($lock['expires_at'] ?? 0) > $now) {
            return false;
        }
        $this->options->update(self::LOCK, [
            'owner' => $owner,
            'acquired_at' => $now,
            'expires_at' => $now + $this->lockTtl,
        ]);
        return true;
    }

    public function lockOwnedBy(string $owner, int $now): bool
    {
        $lock = $this->lock();
        return is_array($lock)
            && ($lock['owner'] ?? '') === $owner
            && (int) ($lock['expires_at'] ?? 0) > $now;
    }

    public function releaseLock(string $owner): void
    {
        $lock = $this->lock();
        if (is_array($lock) && ($lock['owner'] ?? '') === $owner) {
            $this->options->delete(self::LOCK);
        }
    }

    public function recordGeneration(
        string $integrationId,
        string $verifier,
        string $challenge,
        string $owner,
        int $now,
    ): bool {
        if ($integrationId === '' || $verifier === '' || !$this->lockOwnedBy($owner, $now)) {
            return false;
        }
        $operations = $this->operations($now);
        foreach ($operations as $id => $operation) {
            if ($id !== $integrationId
                && in_array($operation['state'] ?? '', [self::STATE_PENDING, self::STATE_CURRENT], true)) {
                $operations[$id]['state'] = self::STATE_SUPERSEDED;
            }
        }
        $operations[$integrationId] = [
            'verifier_hash' => hash('sha256', $verifier),
            'challenge_hash' => hash('sha256', $challenge),
            'created_at' => $now,
            'expires_at' => $now + $this->operationTtl,
            'state' => self::STATE_PENDING,
            'callback_at' => 0,
        ];
        $this->saveOperations($operations);
        return true;
    }

    /**
     * Accept the official plugin's integration-id write only when it belongs
     * to this request or to a legacy/manual value with no recorded operation.
     */
    public function acceptIntegrationId(
        string $integrationId,
        string $currentVerifier,
        string $owner,
        int $now,
    ): bool {
        if ($integrationId === '') {
            return false;
        }
        $operations = $this->operations($now);
        if (!isset($operations[$integrationId])) {
            $this->releaseLock($owner);
            return true;
        }
        $operation = $operations[$integrationId];
        if ((int) ($operation['expires_at'] ?? 0) <= $now
            || !hash_equals((string) ($operation['verifier_hash'] ?? ''), hash('sha256', $currentVerifier))) {
            return false;
        }
        $operations[$integrationId]['state'] = self::STATE_CURRENT;
        $this->saveOperations($operations);
        $this->releaseLock($owner);
        return true;
    }

    /**
     * @return array{allowed:bool,reason:string}
     */
    public function authorizeCallback(string $integrationId, string $currentVerifier, int $now): array
    {
        $operations = $this->operations($now);
        if (!isset($operations[$integrationId])) {
            return ['allowed' => false, 'reason' => 'unknown-operation'];
        }
        $operation = $operations[$integrationId];
        if ((int) ($operation['expires_at'] ?? 0) <= $now) {
            return ['allowed' => false, 'reason' => 'expired'];
        }
        if (($operation['state'] ?? '') === self::STATE_CONSUMED) {
            return ['allowed' => false, 'reason' => 'consumed'];
        }
        if (($operation['state'] ?? '') === self::STATE_SUPERSEDED) {
            return ['allowed' => false, 'reason' => 'superseded'];
        }
        if (!hash_equals((string) ($operation['verifier_hash'] ?? ''), hash('sha256', $currentVerifier))) {
            return ['allowed' => false, 'reason' => 'verifier-mismatch'];
        }
        $operations[$integrationId]['callback_at'] = $now;
        $this->saveOperations($operations);
        return ['allowed' => true, 'reason' => 'ok'];
    }

    public function credentialsStored(string $integrationId, int $now): bool
    {
        $operations = $this->operations($now);
        if (!isset($operations[$integrationId])) {
            return false;
        }
        $operations[$integrationId]['state'] = self::STATE_CONSUMED;
        $this->saveOperations($operations);
        return true;
    }

    /**
     * Sanitized metadata for diagnosis: no verifier, challenge or token.
     *
     * @return array{lock:array<string,mixed>|null,operations:list<array<string,mixed>>}
     */
    public function state(int $now): array
    {
        $lock = $this->lock();
        $operations = $this->operations($now);
        return [
            'lock' => is_array($lock) ? [
                'owner_prefix' => substr((string) ($lock['owner'] ?? ''), 0, 6),
                'acquired_at' => (int) ($lock['acquired_at'] ?? 0),
                'expires_at' => (int) ($lock['expires_at'] ?? 0),
                'active' => (int) ($lock['expires_at'] ?? 0) > $now,
            ] : null,
            'operations' => array_map(
                static fn (string $id, array $operation): array => [
                    'integration_id' => $id,
                    'state' => (string) ($operation['state'] ?? ''),
                    'created_at' => (int) ($operation['created_at'] ?? 0),
                    'expires_at' => (int) ($operation['expires_at'] ?? 0),
                    'callback_at' => (int) ($operation['callback_at'] ?? 0),
                ],
                array_keys($operations),
                array_values($operations),
            ),
        ];
    }

    /** @return array<string,mixed>|null */
    private function lock(): ?array
    {
        $value = $this->options->get(self::LOCK);
        return is_array($value) ? $value : null;
    }

    /** @return array<string,array<string,mixed>> */
    private function operations(int $now): array
    {
        $value = $this->options->get(self::OPERATIONS);
        $operations = is_array($value) ? $value : [];
        $kept = [];
        foreach ($operations as $id => $operation) {
            if (!is_string($id) || $id === '' || !is_array($operation)
                || (int) ($operation['expires_at'] ?? 0) <= $now) {
                continue;
            }
            $kept[$id] = $operation;
        }
        uasort($kept, static fn (array $left, array $right): int => (int) ($right['created_at'] ?? 0) <=> (int) ($left['created_at'] ?? 0));
        $kept = array_slice($kept, 0, $this->maxOperations, true);
        return $kept;
    }

    /** @param array<string,array<string,mixed>> $operations */
    private function saveOperations(array $operations): void
    {
        $this->options->update(self::OPERATIONS, $operations);
    }
}

/** WordPress-backed option store used by the runtime adapter. */
final class WpMercadoPagoIntegrationOptionStore implements MercadoPagoIntegrationOptionStore
{
    public function get(string $name)
    {
        return get_option($name, false);
    }

    public function update(string $name, $value): bool
    {
        return update_option($name, $value);
    }

    public function delete(string $name): bool
    {
        return delete_option($name);
    }
}

import assert from 'node:assert/strict';
import { createHash, generateKeyPairSync, sign } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { canonicalAttestation, verifyRecoveryAttestation } from './bqi-lightsail-recovery-attestation.mjs';

const { publicKey, privateKey } = generateKeyPairSync('ed25519');
const publicPem = publicKey.export({ type: 'spki', format: 'pem' });
const pin = createHash('sha256').update(publicKey.export({ type: 'spki', format: 'der' })).digest('hex');
const now = 1_800_000_000;
const value = {
  schema: 'bakata-qa-recovery-attestation-v1', target: 'bakata-qa-2gb',
  environment: 'staging', origin: 'https://qa.bakata.store', approval_id: 'fixture_approval',
  manifest_sha256: 'a'.repeat(64), importer_sha256: 'b'.repeat(64),
  backup_completed_at: now - 600, restore_completed_at: now - 300, issued_at: now - 100,
  valid_until: now + 100, restore_isolated: true, restore_verified: true, qa_available: true,
};
const run = (v, overrides = {}) => {
  const bytes = canonicalAttestation(v);
  return verifyRecoveryAttestation({
    bytes, signature: sign(null, bytes, privateKey), publicKey: publicPem, keyPin: pin,
    expectedManifest: value.manifest_sha256, expectedImporter: value.importer_sha256, now, ...overrides,
  });
};
assert.equal(run(value), 'ASSERTION_VERIFIED_ONLY');
for (const [field, replacement] of [
  ['target', 'production'], ['origin', 'https://bakata.store'], ['restore_isolated', false],
  ['restore_verified', false], ['qa_available', false], ['valid_until', now],
  ['backup_completed_at', now - 86401], ['valid_until', now + 86400],
  ['issued_at', now + 1], ['restore_completed_at', now + 1], ['approval_id', 'x'],
  ['importer_sha256', 'c'.repeat(64)], ['manifest_sha256', 'd'.repeat(64)],
]) assert.throws(() => run({ ...value, [field]: replacement }), /rejected/);
assert.throws(() => run(value, { keyPin: '0'.repeat(64) }), /rejected/);
assert.throws(() => run(value, { signature: Buffer.alloc(64) }), /rejected/);
assert.throws(() => run({ ...value, extra: true }), /rejected/);
const canonical = canonicalAttestation(value);
assert.throws(() => verifyRecoveryAttestation({
  bytes: Buffer.from(canonical.toString().trim()), signature: sign(null, Buffer.from(canonical.toString().trim()), privateKey),
  publicKey: publicPem, keyPin: pin, expectedManifest: value.manifest_sha256, expectedImporter: value.importer_sha256, now,
}), /rejected/);
const cli = spawnSync(process.execPath, [fileURLToPath(new URL('./bqi-lightsail-recovery-attestation.mjs', import.meta.url))], { encoding: 'utf8' });
assert.equal(cli.status, 2);
assert(cli.stderr.includes('BLOCKED'));
console.log('Recovery attestation fixture: signed scope, digest, isolation, availability and expiry checks; CLI remains blocked.');

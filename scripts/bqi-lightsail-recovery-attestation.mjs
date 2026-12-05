import { createHash, createPublicKey, verify } from 'node:crypto';
import { pathToFileURL } from 'node:url';

const KEYS = [
  'approval_id', 'backup_completed_at', 'environment', 'importer_sha256',
  'issued_at', 'manifest_sha256', 'origin', 'qa_available', 'restore_completed_at',
  'restore_isolated', 'restore_verified', 'schema', 'target', 'valid_until',
];
const SHA256 = /^[0-9a-f]{64}$/;

function requireCondition(value) {
  if (!value) throw new Error('Recovery attestation rejected');
}

// Exported only for deterministic fixture creation; signatures cover exact bytes.
export function canonicalAttestation(value) {
  return Buffer.from(`${JSON.stringify(Object.fromEntries(Object.keys(value).sort().map(key => [key, value[key]])))}\n`, 'utf8');
}

// This checks a signed assertion, not the backup or restore itself. The trust
// anchor and expected digests must be independently pinned by a future operator-
// approved integration; this module's CLI does not accept caller-chosen anchors.
export function verifyRecoveryAttestation({ bytes, signature, publicKey, keyPin, expectedManifest, expectedImporter, now }) {
  try {
    requireCondition(Buffer.isBuffer(bytes) && bytes.length > 0 && bytes.length <= 8192);
    requireCondition(Buffer.isBuffer(signature) && signature.length === 64);
    const key = createPublicKey(publicKey);
    requireCondition(key.asymmetricKeyType === 'ed25519');
    const digest = createHash('sha256').update(key.export({ type: 'spki', format: 'der' })).digest('hex');
    requireCondition(SHA256.test(keyPin) && digest === keyPin && verify(null, bytes, key, signature));
    const value = JSON.parse(bytes.toString('utf8'));
    requireCondition(value && typeof value === 'object' && !Array.isArray(value));
    requireCondition(JSON.stringify(Object.keys(value).sort()) === JSON.stringify(KEYS));
    requireCondition(bytes.equals(canonicalAttestation(value)));
    requireCondition(value.schema === 'bakata-qa-recovery-attestation-v1'
      && value.target === 'bakata-qa-2gb' && value.environment === 'staging'
      && value.origin === 'https://qa.bakata.store');
    requireCondition(value.restore_isolated === true && value.restore_verified === true && value.qa_available === true);
    requireCondition(typeof value.approval_id === 'string' && /^[A-Za-z0-9_-]{8,64}$/.test(value.approval_id));
    requireCondition(SHA256.test(value.manifest_sha256) && SHA256.test(value.importer_sha256)
      && value.manifest_sha256 === expectedManifest && value.importer_sha256 === expectedImporter);
    const dates = [value.backup_completed_at, value.restore_completed_at, value.issued_at, value.valid_until, now];
    requireCondition(dates.every(Number.isSafeInteger));
    requireCondition(value.backup_completed_at > 0 && now - value.backup_completed_at <= 24 * 60 * 60
      && value.backup_completed_at <= value.restore_completed_at
      && value.restore_completed_at <= value.issued_at && value.issued_at <= now
      && now < value.valid_until && value.valid_until - value.issued_at <= 4 * 60 * 60);
    return 'ASSERTION_VERIFIED_ONLY';
  } catch {
    throw new Error('Recovery attestation rejected');
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  console.error('BLOCKED: no approved QA trust anchor or live importer has been provisioned.');
  process.exitCode = 2;
}

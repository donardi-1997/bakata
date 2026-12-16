# Reader CRL refresh (REC-2) and external AWS readback receipt

Scope: Sol integral `07609B50…` §6 («Delta mínimo de CRL para operar de
verdad», «Frontera de concurrencia») and the REC-2 row of §7. This note
declares the exact on-disk contracts. No code in this change calls AWS or
the network, touches a host, or rotates leaves; the AWS import/readback
itself is executed by A3 through its own channel (residual, below).

## 1. `refresh-crl` in the offline issuer

Command (pattern of `revoke`: pin + floor mandatory, `--op-id` and
`--approval-ref` required):

```
python scripts/research_reader_pki.py refresh-crl \
  --vault <vault> --decrypt-key <custodian-key> \
  --recipient-pin <spki-sha256> --expected-ca-pin <ca-der-sha256> \
  --expected-crl-number <floor> [--expected-ledger-sha256 <digest>] \
  [--out-crl <path>] --approval-ref <ref> --op-id <op>
```

Under the vault lock it publishes exactly `inventory.crl_number + 1`
carrying a revoked set identical to the ledger (hence to the CRL it
replaces): refreshing never revokes a healthy leaf and never rotates
leaves. The initial CRL #1 of `init-ca` and the canonical-CRL reuse in
`issue` are unchanged.

Resumability mirrors `op_revoke`, with one strengthening: the intent is
fsynced **before** the inventory advances. `crl-refresh-journal.json`
(schema `bakata-reader-pki-crl-refresh-journal-v1`, mode 0600) binds
`{op_id, approval_ref, generation, ca_sha256, from_number, to_number,
crl_pem, crl_sha256 (DER), pre_refresh_ledger_sha256, refresh_at_utc}`.
A cut after the intent, inventory, vault CRL, journal or receipt leaves
ordinary ops failing closed (`load_inventory` rejects a pending intent);
re-running with the same `op_id`/`approval_ref` completes publication of
that same DER object — never a second DER for the same number — and a
second resume returns the identical receipt byte for byte
(`receipt-refresh-crl.json` in the vault).

Public receipt (`READER_CRL_REFRESHED`, no secrets) carries at least
`{crl_number, crl_sha256, ca_fingerprint, generation, op_id,
next_update_utc, revoked_serials_count}` plus `previous_crl_number`,
`ca_sha256` (same pin) and the ledger fields (`ledger_sha256`).

## 2. Monotonic CRL publication journal (outbox)

`crl-journal.json` in the vault (schema
`bakata-reader-pki-crl-journal-v1`, mode 0600):
`{schema, generation, ca_sha256, entries[]}` where each entry is
`{seq, crl_number, kind (init|revoke|refresh), op_id, crl_sha256 (DER),
prev_hash, published_at, entry_hash}`. Invariants, validated on every
ledger load: `seq` is contiguous from 1, `crl_number == seq` (one
publication per number), `prev_hash` chains to the previous
`entry_hash` (genesis prev is 64 zeroes), and `entry_hash` is the
SHA-256 of the canonical entry without the hash. `init-ca` appends #1,
`revoke` appends its number, `refresh-crl` appends its number — each
after the CRL object is published, idempotently on resume.

Detection: re-publishing a number with a different kind/op/DER, a gap
in seq/number, a broken chain, or a journal whose last entry does not
match inventory+vault CRL (number and DER hash) all reject. A fresh
`refresh-crl` (and a fresh `op_revoke`) refuses to advance unless the
previous number is accredited in the journal. A completed journal
`op_id` can never advance the number again.

Legacy genesis (honest migration): a pre-REC-2 vault at CRL #1 with no
journal gets its #1 entry derived from the signature-checked inventory
+ vault CRL on the first advancing op. A legacy vault already past #1
without a journal is **not** accredited (its intermediate publications
cannot be reconstructed) and advancing ops fail closed until an
operator reconciles the vault explicitly.

## 3. External readback receipt consumed by the runtime

Path (sibling of `reader-identity-trust.json`, root 0600):

```
/etc/bakata/research/reader-crl-readback.json
    == dest.parent / "reader-crl-readback.json"   (dest = /etc/bakata/research/reader-identity)
```

Schema `bakata-reader-crl-readback-v1`. Required keys (no others except
the optional ones listed): `schema`, `ca_fingerprint` (64-hex CA DER
SHA-256), `generation`, `crl_number`, `crl_sha256` (64-hex SHA-256 of
the CRL DER), `next_update_utc`, `readback_at_utc` (ISO-8601 with UTC
offset). Optional: `crl_id` (alias `crlId`), `anchor_id`, `profile_id`,
`anchor_arn`, `profile_arn` — when present each must match the captured
trust binding (ids are derived from its ARNs).

`research_reader_identity.verify_local` gained
`crl_readback=None` (dict fixture, path, or None) and
`require_crl_readback=False`. A supplied receipt is always fully
validated; with `require_crl_readback=True` a None receipt loads the
sibling file and a missing/unreadable one fails closed. Validation
binds, in the same pre-session fence as pin/CRL/serial: CA fingerprint
and generation vs the binding; CRL number and DER hash vs the locally
verified CRL; CRL issuer vs leaf issuer (exact name); receipt
`next_update_utc` vs the CRL nextUpdate; `readback_at_utc` not in the
future and not older than 7 days; `nextUpdate` at least 24 h after the
readback and still in the future. With a valid receipt and a healthy
CRL, prior behaviour is unchanged (the result additionally reports
`crl_readback_ok`, `crl_sha256`, `crl_readback_at_utc`, `crl_id?`).

Call sites that MUST pass `require_crl_readback=True` (all wired in this
change): `catalog_census_runtime.execute` (before provisioning/reserving),
`catalog_census_runtime.capture_worker` (entry and per-page),
`catalog_census_runtime.x509_session` (reader branch, immediately before
the helper invocation), `catalog_census_runtime.prepare_window` (before
any provisioning), `research_reader_window._reader_window` (entry and
`admit`), and `research_reader_identity.probe_identity`. Pure offline
test routes keep working by passing an explicit fixture receipt or by
using the default (no receipt input).

## 4. Delimitation and residuals (honest)

- No new code calls AWS/network. A3 imports each published CRL into AWS
  Roles Anywhere through its own channel and writes the attested
  `reader-crl-readback.json`; comparing a single PEM source,
  `AcceptRoleSessionName`, ARNs and watchdog execution readbacks remain
  A3/operator evidence, outside this runtime.
- Leaf overlap (audited swap vs inert cut) is an owner/A3 window-design
  decision and is **not** decided here: `refresh-crl` does not rotate
  leaves. It only guarantees a fresh, accredited CRL number/DER exists
  for whichever window design the owner chooses.
- A real legacy vault past #1 without a journal needs explicit operator
  reconciliation before any number advance (see §2).

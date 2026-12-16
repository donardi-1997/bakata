# Gen15 recovery IAM adapter (offline proposal)

Status: **offline contract only**. No IAM role, trust policy, session, bucket
policy, SSM document, host unit or AWS resource is created or changed by this
increment. No policy here is applied. `python scripts/bci.py fast` and the
focused suites validate the JSON and the rendered policies; they do not prove
effective AWS permissions.

Files:

- `infra/iam/bakata-gen15-recovery-adapter.proposed.json`
- `infra/iam/bakata-gen15-verifier-observer.proposed.json`
- `infra/iam/bakata-gen15-succession.proposed.json`
- `infra/iam/bakata-host-agent-minimal.proposed.json`
- `infra/ops-control/release_recovery_iam.py` (exact renderer/validator)
- `scripts/test_bci_release_recovery_iam.py` (static tests)

## 1. Identities and why nothing new is created

| Function | Existing principal reused | Session | Parameters |
| --- | --- | --- | --- |
| Recovery adapter (claim, dossier, failure closeout) | `BakataControlProductionCloseout` | `bakata-gen15-recovery-<cid>` | `correlation_id` |
| Independent verifier/observer | `BakataControlProductionCloseout` | `bakata-gen15-verifier-<cid>` | `correlation_id` |
| Succession CAS (separate run) | `BakataControlProductionDispatcher` | existing dispatcher session | none added |
| Host Agent poller | `bakata-control-host-evidence` | `bakata-host-poller-bakata-prod-4gb` | none |
| Host Agent execution | `bakata-control-host-evidence` | `bakata-host-exec-<op-id>` | `operation_id` |

No role is invented. The adapter reuses the closeout principal because
`DenyForeignCloseoutWriter` in `infra/ops-control/storage-template.json`
already admits only `arn:aws:iam::765761474007:role/BakataControlProductionCloseout`
to write under `dispatch-closeout/*`. The verifier uses a **read-only session of
the same role**: it has no `s3:PutObject`. The succession stays in the
dispatcher identity, which already owns `CompareAndSwapLatch`.

Residual risk: an STS session policy is supplied by the caller and can only
narrow the role's identity policy. If a broker ever lets someone assume the
closeout role without the case session policy, the role's full policy
(including ledger write) applies. Enforcing the contract independently needs a
role split or a permissions boundary, which is an owner decision, not something
this offline change can do.

## 2. Exact contract summary

Every S3 object statement carries `s3:ResourceAccount = 765761474007`, which is
the IAM counterpart of the SDK's `ExpectedBucketOwner=765761474007`. A real
call also uses TLS/SigV4 and the regional endpoint.

- Adapter session: one exact latch read, one exact closeout read, one
  `s3:ListBucketVersions` with `s3:prefix` **equal** to the complete closeout
  key and `s3:max-keys <= 1`, version-pinned and current reads only inside
  `dispatch-closeout/recovery/<cid>/`, create-only writes there, and one
  create-only write of the shared closeout slot.
- Adapter writes always require `s3:if-none-match = "*"` and
  `s3:x-amz-server-side-encryption = AES256`.
- Adapter session has **no** latch write, **no** history write, **no** receipt
  write and **no** ledger read or write.
- Verifier session: exact latch read, two single-prefix version listings
  (receipt key and closeout key, `MaxKeys=1`), version-pinned reads of those
  exact keys requiring an explicit `s3:VersionId`, and version-pinned dossier
  reads. It has no write action at all.
- Host poller: one `s3:GetObject` of `observability/host-agent/bakata-prod-4gb/slot.json`.
- Host execution: exact slot read, version-pinned approval/artifact reads, and
  create-only claim/receipt writes for one `operation_id`. No `ssm:*`, no
  `ListBucket`, no delete, no other host prefix.

## 3. Precondition -> permission -> evidence

| Recovery precondition | Identity/session | Exact permission | Evidence produced |
| --- | --- | --- | --- |
| `L15` is the exact live latch row | adapter | `s3:GetObject` on `dispatch-latch.json` | `claim.json` pins `latch_version_id`, `latch_etag`, `latch_sha256` |
| The closeout slot is empty before the CAS | adapter | `s3:GetObject` on the exact closeout key; `s3:ListBucketVersions` with `s3:prefix = dispatch-closeout/<cid>.json`, `MaxKeys=1` | Version listing with exact `Prefix` echo, `IsTruncated=false`, no versions/tombstones/markers |
| One claim per case | adapter | `s3:PutObject` on `recovery/<cid>/claim.json`, `If-None-Match: *`, AES256 | Returned `VersionId`, `ChecksumSHA256`, SSE |
| Event chain is append-only and singular | adapter | `s3:GetObjectVersion` on the previous event; `s3:PutObject` on `events/<ordinal>.json` | Event binds previous ordinal/version/SHA-256 |
| Evidence originals are addressed by content | adapter | `s3:PutObject` on `evidence/<sha256>.json`; `s3:GetObjectVersion` to re-read | Manifest entry key/version/digest/size/source/identity/challenge |
| One canonical manifest per epoch | adapter | `s3:PutObject` on `manifest.json`; `s3:GetObjectVersion` to verify it | Manifest digest pinned into the closeout |
| The failed generation closes without a success record | adapter | `s3:PutObject` on the exact closeout key, `If-None-Match: *`, AES256 | Failure closeout `VersionId`; `execution_authorized=false`; never in the ledger |
| A distinct verifier validates the case | verifier | version-pinned reads of receipt/closeout/dossier; exact-prefix version listings | Signed verifier statement distinct from requester and owner |
| The owner approves the exact manifest | (human identity; recorded fields) | no extra IAM action | `owner_id`/`owner_attestation` over manifest digest, `L15`, epoch |
| A successor is admitted only after the closeout | dispatcher (separate run) | existing `CompareAndSwapLatch`: `If-Match` of `L15` ETag, non-wildcard; create-only history | Gen16 `reserved` row; Gen15 preserved as a historical version |
| The host sees one operation | host poller | `s3:GetObject` on the exact slot | Slot version/ETag/sequence observed locally |
| The host executes on demand | host execution | versioned approval/artifact reads; create-only claim and receipt | Claim confirmed by its own CAS; sanitized receipt |

Absence of a receipt is never treated as proof of no effect: the verifier
listing is one fact among SSM terminal state, host quiescence, `current`
pointer/journal/runtime, lock/markers/lease, backups and staging directory.
A `403`/`404` on `GetObject` is never absence; only a complete empty version
listing is.

## 4. Follow live of the deploy command (M11)

`scripts/bakata_ops_dispatch.py` follows the deploy command with the SSM client
built from `BakataReleaseProductionObserverFollow`. The previous observer proposal
conditioned `ssm:GetCommandInvocation` on
`ssm:resourceTag/bakata-role = prod-staging-observe`. That condition cannot
work: the AWS Service Authorization Reference lists **no resource types and no
condition keys** for `GetCommandInvocation`, so the Allow never applies and the
call is denied. `ssm:resourceTag/*` is not a substitute.

The corrected proposal in `infra/iam/bakata-prod-observer.proposed.json` is the
minimum AWS actually supports:

```json
{"Sid": "ReadInvocationStatus", "Effect": "Allow",
 "Action": "ssm:GetCommandInvocation", "Resource": "*",
 "Condition": {"StringEquals": {"aws:RequestedRegion": "us-east-1"}}}
```

Gen16 hardening splits the combined observer into two proposals. The
follow role above grants **no** `SendCommand` and is the default cut.
Sending the staging-observe document is the separate
`BakataReleaseProductionStagingObserve` proposal
(`infra/iam/bakata-prod-staging-observe.proposed.json`,
`granted_by_default=false`), scoped only to
`arn:aws:ssm:us-east-1:765761474007:document/Bakata-Prod-Staging-Observe`
and `arn:aws:ssm:us-east-1:765761474007:managed-instance/mi-00a0a0f9c8820db5c`;
the previous combined proposal carried an unaccounted document ARN
(`arn:aws:ssm:us-east-1::document/...`) and must never be provisioned.
Neither observer role can send `Bakata-Prod-Deploy` or
`AWS-RunShellScript`. Both trusts are proposed from the protected
dispatcher/job identity, distinct from either SSM emitter; the broker
allowlist for the exact follow query remains pending. The sender
(`BakataReleaseProductionExecution`) keeps only `ssm:SendCommand`; writer and
reader remain separate.

**Residual risk (documented in the JSON):** for the life of the 900 s session
the observer can read any command invocation in `us-east-1`, including
stdout/stderr of unrelated commands. IAM cannot scope this action by command
id, instance, document or tag. Compensating controls: protected-workflow-only
assumption, no list/send/cancel in the session, application queries only the
`CommandId` it just sent and validates `CommandId`+`InstanceId`, sanitized
output, and no output persisted in Git. Live use requires owner authorization;
the sanitized S3 receipt channel remains the preferred long-term path.

## 5. Signatures of the failure closeout (A4)

Today `verifier_attestation` and `owner_attestation` are only checked against
`release_dispatch_latch.ATTESTATION` (`[0-9a-f]{64}`). They are **opaque
attestations**, not verified cryptographic signatures: any 64 hex characters
validate, no key is involved and nothing proves that the named verifier or
owner approved the closeout payload. The adapter proposal declares this
explicitly (`current_state: opaque-attestation`,
`verified_cryptographically: false`).

A future verification contract (not implemented, no key created) is recorded
in the same proposal:

- distinct KMS asymmetric keys for verifier and owner, ARNs fixed in the
  coordinator configuration and never read from the closeout or dossier;
- `kms:Sign` only for the corresponding human principal, `kms:Verify` only for
  the closeout validator, with `kms:MessageType=DIGEST` and
  `kms:SigningAlgorithm=ECDSA_SHA_384`;
- the signed message is the SHA-256 digest of the canonical closeout row with
  both attestation fields removed;
- `verifier_id != owner_id`, distinct key ARNs, and the key ARN plus signing
  time recorded as evidence outside the signed payload.

The proposed KMS statements are metadata only: no current session policy or
identity addition contains a `kms:` action, and a test enforces that.

## 6. Bucket Deny set

`storage-template.json` is untouched. The pinned Deny statements for
dispatch/history/latch/closeout/receipt/ledger remain in force, including:

- `DenyForeignCloseoutWriter` (only the closeout role may write closeout keys),
- `DenyNonConditionalCloseoutWrite` (`If-None-Match: *` mandatory),
- `DenyUnencryptedCloseoutWrite` (AES256 mandatory),
- `DenyCloseoutDeletion` (no delete or version delete),
- the latch CAS guards (`DenyUnconditionalDispatchLatchWrite`,
  `DenyWildcardDispatchLatchMatch`, `DenyDualDispatchLatchConditions`, ...),
- `DenyForeignLedgerWriter` / `DenyLedgerDeletion`.

The recovery dossier is under the same `dispatch-closeout/*` Deny prefix, so the
adapter's dossier writes inherit those guards. The host-agent prefix
`observability/host-agent/*` does **not** yet have equivalent Denys; the host
proposal lists the required guards as `pending_bucket_guards_not_applied`.

## 7. What requires a real AWS change (owner authorization)

None of the following is authorized or performed here:

1. **Applying the identity policy additions** to
   `BakataControlProductionCloseout` and `bakata-control-host-evidence`
   (`s3:GetObjectVersion` on the dossier/closeout, `s3:ListBucketVersions` for
   the exact receipt prefix, host-agent slot/approval/artifact/claim/receipt
   scopes). Requires an explicit owner instruction, reviewed Change Set or
   CLI diff, and negative effective-permission tests.
2. **Enforcing the session contracts.** A session policy only restricts when
   the broker passes it. Independent enforcement needs a role split (adapter,
   verifier, executor) or a permissions boundary; both are owner decisions.
3. **A separate verifier principal.** Today the verifier is a read-only
   session of the closeout role. Full principal separation requires a new role
   and trust relationship, which this increment deliberately does not create.
4. **Host Agent identity.** The existing host role trust is conditioned on the
   SSM agent session. Replacing it needs a Roles Anywhere/PKI profile,
   certificate custody, systemd units and the host-agent bucket guards - all
   outside this proposal and requiring owner/A3 authorization.
5. **Validation tooling.** AWS IAM Access Analyzer, IAM Policy Simulator and
   disposable effective-policy tests against the exact rendered policies are
   required before any live assumption. Local tests cannot prove IAM.
6. **Any change to the S3 bucket policy, lifecycle, versioning or Object
   Lock.** None is proposed; a real change needs its own owner authorization
   and window.

## 8. Offline verification

`python scripts/bci.py fast` runs the static suites. Focused runs:

```
python scripts/bci_local_tests.py --pattern "test_bci_release_recovery_iam.py"
python scripts/bci_local_tests.py --pattern "test_bci_release_targets.py"
python scripts/bci_local_tests.py --pattern "test_bakata_ops_release_ledger.py"
```

The new suite asserts: offline/non-authorizing JSON; no new role; no `ssm:*`,
`iam:*`, `sts:*` or delete action; every write conditional and AES256; no
adapter latch/ledger write; no verifier write; exact case/operation/host
resources; `s3:prefix` equality with `MaxKeys=1`; rejection of a changed CID,
changed operation, changed host, suffix key, wildcard prefix or `StringLike`
prefix; the pinned bucket Denys unchanged; distinct verifier/owner identities
in the failure closeout schema; the follow statement using only the supported
region scope with no `ssm:resourceTag`; and the signature contract declared
opaque with no `kms:` action in any current policy.

## 9. Gaps

- Effective IAM is unverified offline; the proposals are JSON and unit tests.
- The verifier shares the closeout role principal; separation is by session
  policy, session name and human identity, not by a separate role.
- The host-agent prefix lacks bucket Denys and the host identity is still
  SSM-bound.
- `ssm:GetCommandInvocation` cannot be scoped below `Resource: "*"` plus
  `aws:RequestedRegion`; the observer session can read unrelated invocations
  in the region while it lives. Owner authorization is required.
- Closeout attestations are opaque 64-hex values; the KMS verification
  contract is proposed only.
- The recovery coordinator (claim/fence/approval/apply orchestration) is
  implemented offline in BCO-13c; this increment is the IAM adapter contract
  only, and no IAM resource is created here.
- The case-scoped adapter proposal does not yet include a pinned read of the
  predecessor admission, which the coordinator requires. Dossier slot reads
  also fail closed if S3 cannot distinguish an absent slot from `AccessDenied`
  under that session. The fake's `NoSuchKey` does not prove effective IAM.
- The interpretation of CAS succession ("not overwriting" vs changing the
  current version) remains an explicit owner decision recorded in the Gen15
  design.

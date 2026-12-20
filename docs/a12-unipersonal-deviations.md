# A12-4 unipersonal operation proposal (deviations to ratify)

Status 2026-12-20: **proposal only. Nothing here is ratified, signed or applied.**
It does not replace `docs/c8-amendment-single-owner.md` (C8-AMD-1); it records
the additional deviations that the A12-4 pull path needs and that C8-AMD-1
explicitly does not amend (§2, §7). No independence is simulated: one human
holding several role keys is declared as such, never presented as two people.

Sources read for this proposal: `docs/c8-amendment-single-owner.md` §2, §6,
§7 and Anexo B; `docs/broker-unit-and-a12-window.md` §2.4 and §2.9;
`docs/host-pull-closeout-and-recovery.md` §4.2 and §7;
`infra/ops-control/release_host_pull.py:889-976`;
`infra/ops-control/release_pull_closeout.py:566-601,699-720`.

## 1. What C8-AMD-1 already decides

C8-AMD-1 accepts single-owner operation for the C8 sandbox rehearsal, with the
declared residual risks R-1..R-9 (§6), including R-8 ("no independent review of
the owner's own accreditation: an error by the holder is caught by nobody").
Its Anexo B asks, among other fields, `Titular = propietario` and
`firma en dos capacidades ¿sí/no?`. It does **not** amend the two-person gates
of §2, and §7 says it does not accredit the pull channel or any PROD effect.

## 2. Guarantees preserved by one-person operation

These hold regardless of how many humans hold the keys, because they are
cryptographic or machine-checked:

- Every signature binds one exact operation, its pins, its role purpose and
  its window; a substituted plan or pin is rejected (`release_host_pull.py`
  `_require_pull_grant` and the approval validators).
- Two required signatures remain two distinct Ed25519 signatures over the
  same message, produced by two distinct key purposes. One human can produce
  both, but cannot turn them into one signature or reuse one for the other.
- Fail-closed admission: the Host verifies approval, pins, latch and custody
  before claiming; the Control verifies the receipt and ledger.
- Exact-CAS latch, append-only ledger, anchor/floor anti-rollback and evidence
  digests (no silent rewrite of a past window).
- Declared deviations in the acta: the risk is written down by the person who
  takes it, instead of being hidden.

## 3. Guarantees lost

- **Human independence** between the two signers: both signatures can be made
  by the same person in one act.
- **Four-eyes review** of the install, the rollback release and the closeout:
  nobody checks the owner's mistake or malice.
- **Witness separation**: the observer of the closeout can be the same person
  who executed the window.
- **Act separation**: the final A-12 acta can be signed by the implementer.
- **Availability**: if the owner is unavailable, no other person can sign
  (C8-AMD-1 R-1).

## 4. Deviations needing express ratification

| ID | Requirement (source) | One person possible? | Ratification needed |
|---|---|---|---|
| D-1 | Gen16 extraordinary grant signed by owner **and** verifier purposes (`release_host_pull.py:889-949`) | Only by one human holding both keys | "Firmo en dos capacidades el grant Gen16, con la desviación declarada" |
| D-2 | Rollback release with two Ed25519 approvals of **distinct persons** (`release_pull_closeout.py:699-720`) | Only by one human holding both keys | same declaration for the rollback release |
| D-3 | Closeout observer **distinct** from owner and install verifier (`release_pull_closeout.py:566-601`) | No, unless declared | "Acepto que el observador del closeout sea la misma persona" |
| D-4 | Final A-12 acta signed by someone **other than** the implementer (`c8-amendment-single-owner.md` §2) | No, unless declared | "Acepto firmar el acta A-12 como titular e implementador" |
| D-5 | "Two persons present" at window opening (`broker-unit-and-a12-window.md` §2.4 step 0) | No, unless declared | "Acepto abrir la ventana con una sola persona presente" |

D-1 and D-2 are cryptographic acts: they can be honestly executed by one
person with a declared deviation. D-3, D-4 and D-5 are review/witness gates:
ratifying them removes the only check that is not the owner's own.

## 5. Compensating controls that do not fake independence

If the owner ratifies any of D-1..D-5, these reduce (never eliminate) the risk:

- Time separation: signatures in separate acts, each recorded with UTC marks.
- Evidence digests and an external timestamp before the second signature.
- A post-hoc independent audit of the window by a different model or person,
  with the evidence frozen first (this is audit, not a signer).
- A mandatory cool-down between rollback release and its execution.
- Keep the non-ratified gates for the irreversible steps and postpone them
  until a second real person exists.

## 6. Proposed owner decision

1. Ratify D-1 and D-2 with the exact statement and the residual risk recorded
   in the acta; or designate a second real person and keep them unratified.
2. Do not ratify D-3, D-4 or D-5 silently: either accept them in writing or
   leave closeout/final acta pending.
3. Never present a ratified deviation as a satisfied requirement.

## 7. What this document does not do

It does not sign, apply IAM, change keys, touch production or accredit A12-4
or A12-6. A12-6 remains deferred and unaccredited by the owner's 2026-12-20
ratification.

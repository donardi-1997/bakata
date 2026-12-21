# A12-4 unipersonal operation proposal (deviations to ratify)

Status 2026-12-20: **proposal only. Nothing here is ratified, signed or applied.**
It does not replace `docs/c8-amendment-single-owner.md` (C8-AMD-1); it records
the additional deviations that the A12-4 pull path needs and that C8-AMD-1
explicitly does not amend (§2, §7). No independence is simulated: one human
holding several role keys is declared as such, never presented as two people.

Sources read: `docs/c8-amendment-single-owner.md` §2, §6, §7, §10;
`docs/broker-unit-and-a12-window.md` §2.4; `docs/host-pull-closeout-and-recovery.md`
§4.2, §5, §7; `infra/ops-control/release_host_pull.py:889-976`;
`infra/ops-control/release_pull_closeout.py:566-601,699-720`;
`infra/ops-control/release_dual_approval.py:209-211`.

## 1. Fact that frames every deviation

The code enforces distinct **identities and keys**, not distinct humans:

- `release_dual_approval.py:209-211` rejects `approval-not-independent` when
  `signer_id` or `fingerprint` coincide.
- `release_pull_closeout.py:599-601` rejects an observer whose `signer_id` is
  the owner's; `:578` rejects one whose `fingerprint` is in verifier,
  host-identity or owner.

One person can satisfy that only with separate pinned keys per capacity
(owner, verifier, observer). "Two capacities" means exactly this; it does not
mean two people. Whether three such keys exist and are pinned is not verified
here.

## 2. Guarantees preserved

- Each signature binds one exact operation, its pins, purpose and window;
  substituted plans or pins are rejected.
- Two required signatures remain two distinct Ed25519 signatures from two
  distinct key purposes over the same message. One human can produce both but
  cannot merge them or reuse one as the other.
- Fail-closed admission, exact-CAS latch, append-only ledger, anchor/floor
  anti-rollback, evidence digests.
- Deviations are written down and attributed to the person who accepts them.

## 3. Guarantees lost

- Human independence between signers; four-eyes review; witness separation
  for rollback and closeout; separation of the final A-12 acta from the
  implementer; availability if the owner is unavailable (R-1).

## 4. Deviations with exact ratification clauses

Each clause is non-transferable: it covers one operation, one window and one
deviation. It is never cumulative with another window.

### D-1 Gen16 extraordinary grant, signed in two capacities
- Covered by C8-AMD-1: **no** (§2 does not list it; §7.4 excludes the pull channel; Anexo B §7c only declares the deviation for the C8 rehearsal).
- Clause: «Yo, ⟨propietario⟩, firmo en dos capacidades (clave owner y clave verifier, con `signer_id` y fingerprint distintos) el grant extraordinario Gen16 de la operación ⟨op_id⟩, ventana ⟨UTC⟩, SHA ⟨…⟩. Declaro que el requisito de dos firmantes de personas distintas NO se cumple: es una desviación declarada, no una acreditación.»
- Consequence: no cross-review of the install; one person's error or intent can authorize it.
- Scope limit: only that operation and window; never D-2, the observer, the acta, PROD or A12-6.
- Residual risk: high. Useful control: time separation with UTC marks and digests frozen before the second signature.

### D-2 Rollback release, two approvals
- Covered by C8-AMD-1: **no** (§2 row 2 and §7.3 exclude it; §7.6 says the C8 rehearsal credits direct recovery only).
- Clause: «Firmo en dos capacidades (`pull-rollback-release-owner` y `-verifier`) la liberación `rollback-release-v1` de ⟨CID⟩, sobre la evidencia de recuperación ya congelada. Declaro que el requisito de dos personas distintas y de «dos personas presentes» (§4.3 pasos 3-4) NO se cumple: es una desviación declarada.»
- Consequence: no independent validation that the rollback is correct; a wrong or malicious rollback is signed by one hand.
- Scope limit: only that release; no latch reset, installer retry or data restore.
- Residual risk: high. Useful controls: cool-down before execution; `signed_at` after the record (already enforced, `release_pull_closeout.py:718`); never pre-sign (AE-4).

### D-3 Closeout observer
- Covered by C8-AMD-1: **no** (§2 row 3).
- Correction: "the same person" is not enough. The code needs a third pinned `observer` key, distinct from owner, verifier and host-identity; without it the closeout is blocked (`evidence-observer-independence-unavailable`).
- Clause: «Acepto que el observador de evidencia del closeout de ⟨CID⟩ sea yo mismo, con una clave `observer` propia y pinneada, distinta de mis claves owner y verifier. Declaro que el requisito de observador distinto del propietario y del verificador NO se cumple como independencia humana: es una desviación declarada.»
- Consequence: a terminal closeout is attested by whoever executed it; no human contrast on a biased or false closeout.
- Residual risk: high. Useful control: post-hoc audit over frozen, digested evidence; a third key only satisfies the form.

### D-4 Final A-12 acta signed by the implementer
- Covered by C8-AMD-1: **no** (§3 keeps the separation; §2 rows 1 and 4).
- Correction: the requirement comes from the runbook (line 843), signer §2.6, `broker-unit-and-a12-window.md` `T_ACTA` (line 485) and closeout §5 (line 298), not only from §2; the titular/implementer separation clause must be named too.
- Clause: «Firmo el acta A-12 de la ventana ⟨id⟩ como propietario, titular e implementador. Declaro que NO se cumple que la firme una persona distinta de quien instaló o ejecutó, ni la separación titular/implementador de §5: es una desviación declarada.»
- Consequence: no independent review of the PASS/FAIL table (R-8). Residual risk: medium-high. Useful control: independent post-hoc review of the frozen evidence (meaningful for a document, unlike a cryptographic signature).

### D-5 One person present at the opening
- Covered by C8-AMD-1: **no** (§2 row 5; affects AE-6a and AE-2..AE-5).
- Clause: «Abro la ventana A-12 ⟨id⟩ con una sola persona presente (yo). Declaro que el requisito de dos personas presentes de `broker-unit-and-a12-window.md` §2.4 paso 0 y `T_PRE` NO se cumple: es una desviación declarada.»
- Consequence: nobody can intervene if the holder fails while SSM is masked (adds to R-1).
- Residual risk: high; no §5 control substitutes presence. Note: `T_PRE` still requires titular and substitute in writing, which C8-AMD-1 defers but does not satisfy.

## 5. Corrections to the first version of this proposal

1. `T_PRE` (titular and substitute in writing) was missing: ratifying D-5 does not unblock it.
2. The rollback release (D-2) is a separate gate; a D-1 ratification never extends to it.
3. The titular/implementer separation clause belongs to D-4 explicitly.
4. Two signatures from one person are cryptographically distinct but this does not mitigate D-1 or D-2.
5. Ratifications are not transferable across windows or accumulated.

## 6. Would-be ratifier statement

Any of the clauses above must be copied verbatim into the acta, next to
`Anexo B` field c (`firma en dos capacidades: sí/no`), and the acta must say
which requirement is declared and which remains unsatisfied.

## 7. What this document does not do

No signature, no IAM change, no key change, no production action, no
accreditation of A12-4 or A12-6. A12-6 remains deferred and unaccredited by
the owner's 2026-12-20 ratification.

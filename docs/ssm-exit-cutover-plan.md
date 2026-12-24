# SSM exit: cutover plan (deploy path without SSM)

Status 2026-12-21: **planning record. Nothing here is executed and production is
untouched.** It sequences the acts already listed in
`docs/a12-production-transition.md` into a cutover with entry/exit gates, stop
conditions and a return path. It adds no new authority.

Sources: `docs/a12-production-transition.md` (§1-§12), `docs/ssm-exit-rescue-channel.md`,
`docs/host-pull-closeout-and-recovery.md`, `docs/broker-unit-and-a12-window.md`,
`docs/c8-amendment-single-owner.md` (GA-7/GA-8), `odd/tasks/mvp-technical-blockers.md` S7/T29-T33.

## 1. Principles

1. One deploy channel at a time. A real release is delivered by pull **or** by
   SSM, never by both, and never retried through the other channel.
2. SSM leaves the deploy path first; the SSM agent stays installed as rescue
   until the independent rescue channel is proven on that environment.
3. The rescue channel never depends on the channel being retired.
4. Every phase has an entry gate (evidence), an exit gate (evidence) and a
   stop condition. No gate is waived silently.
5. IAM and production changes are owner acts with explicit authorization.

## 2. Starting point (2026-12-21)

| Item | State |
|---|---|
| Pull path code (observe/stage/install/rollback/closeout) | implemented, offline suites green |
| Pull path live evidence | observe PASS (obs8/obs25), stage PASS (obs25), install dispatched but NOT executed (host defects; lineage frozen), rollback/closeout live blocked |
| SSM agent on the host | installed, used by the deploy path and as rescue |
| Rescue without SSM | console path accredited in the sandbox only (GA-7); PROD not rehearsed |
| PROD host boto3 | 1.34.46: pull claim would fail (`claim-not-owned`) |
| Second signer / deviations | unresolved (D-1..D-5) |

## 3. Phases

### F0 - Prerequisites (no live change)
Entry: owner authorizes the pilot.
Acts: ratify D-1..D-5 or name a second person; PROD host boto3 upgrade to the
pinned wheels (`a12-production-transition.md` §11); runtime package and units;
ledger created; real custody ceremony for pins/registry/anchor/trust; broker
handler confirmed (§9-§10).
Exit: every act recorded with evidence; the read-only preflight of
`a12_window_run.py` does not stop.
Stop: any pin/registry/anchor mismatch, or a custody item missing.

### F1 - Rescue rehearsal without SSM
Entry: F0 exit.
Acts: sandbox first, then PROD pilot if authorized: deliberate SSH lockout with
the pull path stopped, restore from the Lightsail console, marks
`t_alert`/`t_access`/`t_restored`/`t_recovered` persisted outside the host
(`ssm-exit-rescue-channel.md` §4).
Exit: GA-8 RTO met without using SSM.
Stop: the console cannot restore access, or SSM is needed.

### F2 - Sandbox canary of the whole pull sequence
Entry: F1 exit; a fresh sandbox baseline (the old lineage is frozen evidence).
Acts: one intake and one observe -> stage -> install window with fresh
approvals; then rollback and closeout by pull with their grants.
Exit: receipt, ledger, latch final phase, slot, pointer, health and the manual
checklist of `host-agent-operations-runbook.md` §3.8 verified.
Stop: any unverified receipt/ledger, or the Host refuses the claim.

### F3 - PROD pilot window (SSM still the deploy channel)
Entry: F2 exit; PROD preflight green; owner and second signer present.
Acts: short window with SSM masked, pull observe only (no install), restore
verified; CloudTrail counted.
Exit: no SSM event in window; restore verified; anchor valid.
Stop: restore unverified, or any SSM event in the window.

### F4 - Fence and first PROD pull deploy
Entry: F3 exit; owner authorizes the IAM fence.
Acts: attach `DenySsmSendDuringPullEpoch` to every SSM sender identity that can
reach the node (`a12-production-transition.md` §12, after proving no other
SendCommand path); deliver one staged -> install by pull with fresh approvals.
Exit: install receipt succeeded and the §3.8 checklist verified; no SSM send.
Stop: a sender path is found unfenced; the fence is removed only by owner act.

### F5 - Retirement
Entry: F4 exit repeated for a second release, rescue proven on PROD.
Acts: disable the SSM agent on the host, revoke the sender identities' SSM
permissions and the node from SSM, remove the SSM-based Control paths.
Exit: the deploy path has no SSM dependency (code and IAM readback).
Stop: any remaining SSM dependency in the deploy path.

## 4. Return path during the transition

- While SSM is installed, the deploy path can be returned to SSM only by the
  owner removing the fence (explicit act, never automatic) and with a new
  operation.
- After F5 the return path is the rescue channel plus a reinstall of the SSM
  agent only if the owner explicitly reopens it.
- A release delivered by pull must never be re-sent by SSM: the operation ids,
  approvals and receipts are create-only.

## 5. Stop conditions (union of the existing ones)

Missing anchor validity; pins/registry mismatch; restore checksum failure; an
SSM unit that does not return to active/enabled; a rescue channel that cannot
be proven; a required signature by the same act without ratification; a latch
in `send-intent` without a claim window; any receipt/ledger item unverified.

## 6. Open owner decisions

1. Ratify the unipersonal deviations or name a second person.
2. Authorize the PROD runtime upgrade and the custody ceremony date.
3. Authorize the IAM delta and the SSM fence.
4. Decide the rescue channel for PROD (console only, or EC2 Instance Connect
   after a rehearsal).

## 7. What this plan does not do

It does not touch AWS, IAM or production, does not reuse any expired approval,
and does not publish `idle` over the frozen sandbox lineage.

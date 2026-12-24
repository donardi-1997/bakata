# SSM exit: rescue channel plan (no SSM)

Status 2026-12-21: **planning record. Nothing here is executed.** It defines the
out-of-band rescue channel that must exist before SSM is retired from the
deploy path, so a broken host is never reachable only through the channel
being removed.

Sources: `docs/c8-amendment-single-owner.md` (GA-6/GA-7/GA-8, routes A and B),
`docs/a12-production-transition.md` (§3 rescue, §5 RTO), `docs/broker-unit-and-a12-window.md`
(A12 window marks), `odd/tasks/mvp-technical-blockers.md` T29.

## 1. Goal and boundary

- Goal: restore operator access to a host whose deploy path no longer uses
  SSM, within the accredited RTO (GA-8: `t_recovered - t_alert <= 60 min`;
  access `t_access - t_alert <= 30 min` if ratified).
- Boundary: the rescue channel restores **access and host health**. It is
  not a deploy channel and never publishes, stages or installs a release.
- Rule: the rescue path must not depend on the pull path, on the poller, on
  the broker or on the units under rescue. It may use the AWS management
  plane and the Lightsail console.

## 2. Channels, with evidence status

| Id | Channel | Independent of | Status | Evidence |
|---|---|---|---|---|
| A | Lightsail browser console (web shell + firewall editor) | SSH, SSM agent, pull path | **Accredited in sandbox (GA-7)**; PROD not rehearsed | `c8-amendment-single-owner.md` GA-7 |
| B | SSH with the Lightsail firewall rule open to the operator IP and the owner key | SSM agent, pull path | Standard operator access; depends on the owner IP and key custody | GA-5 |
| C | EC2 Instance Connect (short-lived SSH key) | Long-lived key | **Unverified on Lightsail**: IAM permission, port 22 and agent presence on the image are not proven | `infra/bqi/evidence/cfn-iam-service-reference-snapshot.json` only mentions the service |
| D | Lightsail management plane (open/close firewall, reboot, snapshot) | Host login entirely | Available; it repairs A/B, it is not a shell | GA-7 uses it |

Notes:
- A is the only channel accredited without SSM, and it is the primary rescue.
- C is attractive (no standing key) but must not be relied on before a sandbox
  rehearsal proves it works on the Lightsail image. Do not assume it (GA-6).
- B remains the fallback for bulk work once A restores the firewall.
- No channel here depends on the SSM agent. Retiring SSM does not retire them.

## 3. Prerequisites before SSM leaves the deploy path

1. The Lightsail console access for the account is verified (login, MFA,
   region, the instance visible) in a read-only pass.
2. The owner SSH key is available and its custody documented (it is not
   committed; the path is outside Git).
3. The instance firewall has a default-deny posture with an explicit operator
   rule that the owner can edit from the console.
4. The host keeps a root-capable account for the console shell (Lightsail's
   browser console logs in as `ubuntu` with sudo).
5. The rescue marks file lives outside the host (the evidence directory) so a
   dead host cannot lose it.

## 4. Rehearsal protocol (sandbox first, then PROD pilot)

Deliberately unreachable SSH (firewall closed to the operator) with the pull
path stopped, then:

- `t_alert` when the owner declares the lockout.
- `t_access` when the console shell answers.
- `t_restored` when the firewall rule and SSH are verified again.
- `t_recovered` when a read-only host check (units, SSM-independent) passes.
- Acceptance: every mark in UTC, persisted outside the host; GA-8 RTO met;
  no SSM used at any point of the rehearsal.

Do not rehearse on PROD before the pilot allows it; the sandbox GA-7 evidence
is the current accreditation.

## 5. Stop conditions

- Any step requires SSM to regain access: stop, the rehearsal is invalid.
- The console cannot edit the firewall or cannot open a shell: stop and record
  it; the rescue is not accredited for that environment.
- RTO exceeded: record the failure; do not extend the window silently.

## 6. Not verified

- PROD Lightsail console access and instance identity.
- EC2 Instance Connect on the Lightsail image (channel C).
- The PROD RTO (only the sandbox GA-7/GA-8 evidence exists).
- Whether the browser console shell survives a host that is booted but has no
  network: unproven; the snapshot/reboot path of the management plane is the
  fallback for that case.

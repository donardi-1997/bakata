# Autonomous catalog census controller — proposed identity only

Target account 765761474007, us-east-1, production. Do not deploy into another
account. Independent from reader, writer, SSO, SSM and existing collector
roles. Dedicated controller-only CA and leaf subject CN `bakata-intelligence-catalog-census-controller`.
Create the CA/key on the intended trusted host; transfer only public CA PEM.
Never commit private keys or temporary credentials. The stack provisions
both anchor and profile disabled, with no activation parameter and no timers.
Provisioning and later activation require explicit operator approval.

Role `BakataIntelligenceCatalogCensusController`, session 900 seconds, fixed trust anchor, account and CN.
Inline role and profile session policies are identical. It can read, enable
and disable exactly the existing reader profile/anchor; create/read/delete
the two watchdog name patterns in the exact group, list schedule metadata,
pass only that role to Scheduler.
No direct secret retrieval, supplier writes, writer modification, new IAM
roles, new access keys, watchdog updates or arbitrary scheduler targets.
ListSchedules is account-wide read-only because the API does not support
resource-level restriction for that action. Caller must filter exact group.

27 AWS IAM custom-policy evaluation results matched expectations for the
candidate: reader scope, writer denial, exact schedule names and group,
no UpdateSchedule, exact PassRole service, secret read/write and IAM admin
denials. This is simulated policy evidence, not live STS or authorization
to make changes. The recovered OpenCode runtime uses this exact controller role name; its local proposed template enabled both identity resources by default and had a broader schedule prefix. Retain this disabled, narrower candidate, and remove the duplicate template after the recovery snapshot is published. No IAM policy reads are required by the recovered runtime. Reconcile exact runtime requirements with PR #289 before
deploying. No attached managed policies or static access keys.

## Important limits

IAM cannot enforce that both watchdogs are armed before the reader is
enabled, or that the controller deletes its schedules only after confirmed
closure. The controller is privileged for reader activation; keep its key
root-only, outside worker containers, and keep watchdog independently
disable-only. A schedule name wildcard is not a validation of its target
payload or exact hex syntax. Runtime must verify both schedules/targets,
budget, deadline, exclusive claim, kernel lease, close in finally, and
retain watchdog on uncertain close. Disabling profile/anchor does not
revoke already issued sessions; retain the independent network cutoff.
Do not enable the controller or reader, install timers or contact Dropi
from this PR. At 130 unique products, next page 14; remaining proposed
budget 87 calls (not yet authorized for recurring execution).

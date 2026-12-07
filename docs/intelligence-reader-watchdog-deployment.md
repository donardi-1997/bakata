# BIF-01C reader watchdog deployment — 2026-12-07

CloudFormation stack bakata-prod-reader-stop-watchdog in us-east-1
CREATE_COMPLETE, termination protection enabled, exact template from
8880e6c9. Dedicated schedule group ACTIVE and execution role created.
Readback confirms only DisableProfile and DisableTrustAnchor for the
specific reader resources; trust limited to Scheduler, account and group.
Seven individual IAM simulations returned expected results (two allowed,
five denied including writer stop, reader enable and secret read).

Initial CreateSchedule rejected lowercase profileId with ValidationException
requiring ProfileId. No schedule existed afterward. Corrected both
universal-target inputs to PascalCase (ProfileId, TrustAnchorId); both
schedules created and independently read back with expected targets,
time, enabled state and retry policy. Regression test uses literal input
keys and IDs rather than comparing only generated values to themselves.

Probe run reader-e7b8cff97ac044ba, scheduled 2026-12-07T21:19:00Z,
group bakata-prod-reader-stop. Both reader resources already disabled.
No reader activation, session, secret read or Dropi call. Delivery is
not yet verified; require CloudTrail evidence for both API invocations
with the exact Scheduler role and targets, and verify reader remains
disabled and writer unaffected. Reconcile completed schedules before any
future activation. No permanent systemd deployment or production reboot.

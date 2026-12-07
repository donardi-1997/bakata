# Disposable real Docker admission rehearsal

No disposable EC2 instance was present in us-east-1 at inventory time.
Only existing production and QA Lightsail instances were listed. Neither
is used for this test.

A separate GitHub-hosted Ubuntu 24.04 job installs the exact candidate
unit files, enables the two hard dependencies on actual Docker, and uses
two wholly synthetic durable stop intents. No AWS credentials, supplier
traffic, image pulls, commercial data or deployment. The script refuses
existing Bakatá state or containers and runs only on a disposable hosted
runner. The fixture provider IP is never contacted.

Each guard is independently corrupted after stopping the real daemon
and removing only the two fixture tables. Socket admission must fail
with the corresponding actual stop unit failed and Docker inactive.
Valid state must permit socket activation and direct service start.
A CI-only ExecStartPre verifies both exact kernel drop tables before
dockerd starts; this assertion is not installed in production. The job
also performs systemd-analyze verify of the actual candidate units.
The runner is discarded with its test state and stop tables.

This is a real daemon cold-start test, not a complete operating system
reboot, production UFW reload test or proof of post-Docker recovery.
No production install or identity activation is authorized by this
result alone. CI execution pending at initial publication.

## Initial CI failure and correction

Run 47926197370 verified the real unit graph and first corrupt guarded
intent blocked Docker. A queued socket connection repeatedly retriggered
failed admission, hitting start limits; the whole rehearsal did not pass.
Run 47926197607 also rejected the new workflow concurrency contract.
The correction adds standard PR-only cancellation, bounds socket trigger
repetition in the disposable fixture only, stops the socket before daemon
reset, verifies both valid unit sandboxes first, and requires per-case
journal evidence plus verification of the other valid guard. Production
units are unchanged. Full exact-head validation remains required.

## Second CI execution

Run 47926824824 confirmed valid real unit sandboxes and both dependency
failure events. The live-corrupt case attempted to read the healthy
guarded table before the sibling oneshot completion; journal records its
successful closure after the failed live dependency. The fixture now
waits for the exact sibling success record and inactive/success state
before checking the kernel table and stopping the socket. A 15-second
bound fails closed, without restoring missing tables in the assertion.
Offline contracts passed after concurrency correction. No production
unit change and no successful whole rehearsal claimed yet.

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

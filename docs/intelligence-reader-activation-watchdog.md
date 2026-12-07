# BIF-01C — independent disable watchdog candidate

On production, SSM fec2258c-0395-49d6-87c7-2f4915cd6369 verified the
guarded persistent state exists, but permanent systemd stop/recovery units
are not installed. WordPress and MariaDB were healthy. Reader anchor and
profile are disabled. No dedicated reader-close schedule was observed.

SSM 4722b523-ceda-42dd-b4bb-ccda622c422e executed the exact emergency
stop modules from main 31829453 inside a fresh disconnected kernel network
namespace, using the existing durable stop intent read-only. Initial and
repeated restoration verified. Host table inventory and commercial
container IDs/start times remained unchanged. This validates the kernel
operation, not actual host boot ordering or firewall persistence.

The separate watchdog template creates only a dedicated schedule group
and a Scheduler execution role restricted to DisableProfile and
DisableTrustAnchor on the two reader resources. No writer permissions,
enable operation or secret permissions. The candidate adapter builds
two one-time schedules and reads back both. It retains partial disable
schedules and blocks on uncertainty. No activation caller is added.

AWS documentation:
- https://docs.aws.amazon.com/scheduler/latest/UserGuide/managing-targets-universal.html
- https://docs.aws.amazon.com/service-authorization/latest/reference/list_rolesanywhere.html

Before activation: deploy the foundation after review, verify exact role
trust and policies, exercise both targets on the already-disabled reader
and verify invocation independently (including CloudTrail and resulting
state), exclude outstanding older schedules, serialize activation, and
verify both schedules before enabling. Scheduler delivery has minute
precision and possible failures; it is a backup closure, NOT a strict
expiry guarantee. Keep an independent manual/finally disable path and
verify both resources disabled after use. Existing issued credentials
remain valid until expiry unless separately revoked. Do not activate
until actual boot safety and lifecycle requirements are resolved.
No watchdog deployment, schedule, reader session or provider call in
this change.

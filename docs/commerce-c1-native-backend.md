# Native C1 backend candidate

Extracted from the verified hosted-runner backend (run 48702205241). Reuses
native immutable runtime checks, full exact-ID Docker operations, root-private
policy CAS, gateway validation independent of parked WordPress, and strict
database profile. The backend is not wired into CLI or systemd. The production
host and application-access fence must be verified by its caller under the
existing lock. Recovery startup of stopped DB/WP, fixture-independent
integration tests, actual host package reconciliation and independent A1
review remain mandatory. No commercial traffic or activation is authorized.

Stopped recovery preparation validates the full recovery plan, database and all
stopped slots before starting the DB, then only the selected canonical WP.
Preparation failures attempt exact-ID stop of resources started by that call.
A failure later in the outer transaction remains fenced for reconciliation.

# Production backup identity correction (candidate, not installed)

The latest listed remote recovery point is backup-20261210T003122Z, with source ee6bccce and runtime 80a3c10a. Control observes source 3899853. The historical producer uses constants instead of effective runtime identity and omits the executor's SHA256SUMS file. Neither a fresh timestamp nor a successful isolated drill establishes current runtime custody.

This candidate binds local capture to the verified current composite manifest and exact read-only code mounts under the existing operations lock; rechecks identity after WP restart and writes checksums in the format required by the executor. Existing local receipt schema is retained. A missing current pointer or unverified identity blocks capture, not a fallback to historical constants.

No host operation, backup publication, restore, role change, or activation is authorized by this change. The existing remote runbook and unresolved security controls still apply. Independently verified fresh remote backup, exact runtime/migration policy, writer containment and restore evidence remain required. Existing prepared source ef2c4f0 and artifact 16585335058 are unchanged. Do not rerun publication or dispatch on account of this offline correction alone.

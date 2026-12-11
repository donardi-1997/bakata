# BCO-03 — Production receipt admission (offline contract)

## Coordination
PR #586 owns the C1 runtime and executor, including its transactional latch and recovery. Do not duplicate or edit those files in this increment. Its native fixture proof is not an installed-host attestation. PR #574 owns the gateway. Neither this document nor the evidence validator activates either component.

## Gap
The existing CLI receipt reports SHA, correlation ID, a local release path, verification scope and status. It does not bind the GitHub workflow attempt, SSM command ID, selected artifact digest, observed effective runtime digest or authenticated backup/restore evidence. A successful CLI result or green workflow is therefore insufficient for Release Center success. The existing executor's backup checksum check is not proof of a restore drill.

## Contract
A future trusted receipt producer and consumer must supply a closed schema `bakata-control-prod-receipt-v1` and an independently sourced request context: full candidate SHA, recomputed correlation ID, CI run/attempt, artifact ID and GitHub digest, expected runtime manifest digest, actual deploy run/attempt and SSM command ID, fixed PROD node and document v1. Bind observed effective runtime digest to expected, preserve previous runtime digest and references to independently verified backup and restore receipts. Observe after dispatch and no later than the trusted validation clock. Require pass for runtime inventory, WordPress, WooCommerce, MariaDB, Bakatá Core, proxy and security. No raw logs, paths, secrets or commercial recovery claim.

The pure matcher in release_ledger.py validates exact fields, values and temporal binding. It deliberately returns verifying and deployment_verified=false even on a perfect match: the trusted channel, actual host observation and backup/restore receipt validation are not implemented. Do not call ledger append with succeeded on the basis of this matcher alone. Existing generic ledger behavior is unchanged; no production consumer is wired. Receipt time bounds are not a liveness/health SLA.

## Next integration
Coordinate host producer with C1 owner once its candidate stabilizes. Independently derive expected runtime manifest from verified immutable release; validate the installed wrapper, effective runtime, fresh backup and isolated restore; publish sanitized evidence using a restricted identity and fixed destination. Use conditional writes, idempotent request/command reconciliation and an authenticated versioned receipt. Only then add an admission gate before terminal success and validate rollback, including interruption and lost responses. Never restore commercial DB automatically. No AWS changes or SSM commands in this increment.

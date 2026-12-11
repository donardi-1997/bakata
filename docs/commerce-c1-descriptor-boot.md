# C1 prepared descriptor and boot eligibility

Prepared descriptors are immutable, transaction-keyed, mode 0600 and atomic,
under the same private journal directory. Reconstruct from the exact outer
receipt ID, never from the latest filename. Same content can be saved again;
conflicts are refused. The boot eligibility checker refuses an installation
marker, active journal, nonterminal outer receipt, or mismatched terminal
archive/release. It makes no Docker changes. Legacy startup is unchanged.

The checker is not yet wired to systemd: boot must hold the shared operations
lock across validation and startup, and a dedicated recovery path must handle
pending transactions with stopped WordPress/MariaDB. This is a separate gate,
not automatic recovery. Also correct undefined DB_ID in the existing boot
readiness function, using the existing pinned database name. Actual host
packaging and boot rehearsal are still required.

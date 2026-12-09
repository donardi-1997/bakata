# Dropify catalog validation — parallel execution

Baseline hosted job durations from 2026-12-06: 466s (47663286465),
522s (47661988715), 526s (47657917871). In 466s run, coordinator/mTLS/crash
step 318s (68%), catalog WordPress 77s, live candidate 29s, normal offset
22s, remainder 20s. Queue excluded.

Parallel jobs: prepare validates exact original, hardening, 100k benchmark,
rollback, builds variants, fetches WooCommerce once, seals CI-only inputs;
receipts unit/emulator independent; WordPress matrix 3 variants; research
matrix 5 independent shards on hosted runners. Normal contains original
standalone CLI smoke + normal + watchdog exercise, crash contains legacy
crash, windows contains window1->window2, recovery contains
window1-recovery->window2-crash, missing contains window1-missing->
window2-missing. Default script all preserves previous serial behavior.
Paired windows stay in the same shard with identical cooldown and durable
ledger; no ledger export or copying. No safety checks removed, timeouts or
cooldown shortened. Existing network, credential and hosted CI guards stay.

All jobs consume inputs from the same workflow run, checking every SHA-256
before use; Woo digest records downloaded bytes, not an independent release
approval. Intermediate artifact is named dropify-catalog-ci-inputs and is
not a certified package. Aggregate catalog-package retains exact name and
original validated artifact filename/contents; explicit all-success gate
even if a dependency fails/skips. Branch protection settings could not be
read with current integration (403); no settings modified.

Expected critical path becomes prepare + slowest parallel shard + final
aggregate, instead of summing all scenarios. Target ~3–4 minutes if runners
are available, not measured until exact new CI completes. Additional runner
setup, duplicate image pulls/builds and emulator installation may increase
aggregate runner minutes (and Actions cost depending on plan) despite lower
elapsed time. No new AWS costs, no provider calls. Keep full matrix; don't
trade correctness for duration.

## Commercial candidate lane

The commercial lane uses the same audited original ZIP and existing cumulative
patches without the experimental zero-based offset or catalog-only changes.
It adds one parallel WordPress job (four variants total), seals its own ZIP
and rollback rehearsal in INPUTS.sha256, and publishes the separately named
commercial candidate only after the existing all-success aggregate gate.
The original catalog-only validated artifact contract remains unchanged.
This verifies boot and synthetic draft CRUD with zero provider calls; it does
not verify actual import, real credentials, real orders, stock or payments.

# C1 first guarded release bridge (candidate only)

The active PROD topology is already C1 (SSM audit 65d4a81b-137e-4eb1-8f29-98dd958a5318). The current immutable release lacks C1SchedulerContainment.php. The normal C1 release entry requires both releases to have the guard; do not weaken that contract or fabricate old-release evidence.

This candidate MU loader uses the exact guard from 2bd9f019e2463f8ff1e8b470b48ca17c94494538 (SHA256 b01094e9a84ef3a20ded8d76e8ff71b303d0529e042a3b092fa20671363dbb79). It is deliberately outside wp-content, not installed by the normal release builder. The future reviewed installer must place the exact loader at the root of the persistent MU directory as 000-bakata-c1-first-release.php, and the pinned companion in bakata-c1-bridge/guard.php. Review all existing MU plugins and actual WP_PLUGIN_DIR first. The companion must not be an automatically loaded top-level MU file. No installer is provided here.

If the native guard exists, require its exact same bytes; if absent, use the exact companion. In either case, require existing strict DISABLE_WP_CRON and WP_HTTP_BLOCK_EXTERNAL flags. Set the C1 async opt-in only for this explicitly enrolled maintenance profile; reject an explicitly false flag. Native Core subsequently requires the same path and registers identical hooks. Do not remove the bridge during a rollback or assume a missing guard is safe.

## Remaining gates

1. Verify actual writable WordPress volume custody and effective PHP configuration, MU loading order, all active plugins and other writer paths, including pre-bootstrap and shutdown hooks. A PHP bootstrap can mutate data. This bridge is not a sandbox or general writer containment.
2. Isolated native WP/WooCommerce proof for exact old/new guard selection, authenticated/anonymous AJAX, direct cron, and rollback to legacy. Synthetic PHP fixture alone is insufficient.
3. Separate transaction-bound bridge policy and collector that admit the exact loader and companion hashes and reflection origin; bind the exact old and new release digests, config, runtime IDs, private fence, writer inventory and zero in-progress actions. Preserve the strict normal admission contract. A missing native guard is only legal for the explicitly reviewed original release.
4. Native integrated cutover rehearsal, including interrupted installation/rollback, root-private file custody and safe atomic enrollment before PHP workers are allowed to run. Verify the existing runtime does not execute hooks while enrolling. Retain the bridge through any legacy rollback.
5. Reconcile main and the host wrapper package, ensure restored fresh backup and explicit exact operator approval. No self-enrollment or live modification from this PR.

No production execution or authority follows from this document or the test results.

# Supply-chain security — initial offline / public-registry candidate

This independent PR adds a read-only security workflow. It never assumes AWS credentials, executes scanned containers or deploys. Trivy v0.77.0 Linux amd64 release is pinned to the SHA-256 reported by upstream GitHub release asset metadata: https://github.com/aquasecurity/trivy/releases/tag/v0.77.0. This is checksum verification, not a verified signature or attestation. The advisory databases remain updated at runtime.

Scope:
- Exact declared versions in the coordinator hashed lock and AgentCore pilot requirements; normalize to requirements.txt without dependency resolution or installation. SBOM coverage is checked against every declared component.
- Unique digest-pinned external images referenced by tracked Dockerfiles and Compose manifests, the BQI Lightsail runtime manifest, and literal deployment/approval-script image pins; scan linux/amd64 remotely. The inventory also validates the allowlisted dynamic image slots in candidate/local Compose files and requires ECS task definitions to compose ECR repository URIs with constrained, non-empty SHA-256 digest parameters. Dynamic values are not sent to the registry scan matrix; CI-built candidate images are scanned by their separate jobs. Local build output tags are excluded explicitly. The inventory fails closed for unknown or mutable external references. Inline workflow-only image references and built application images are not covered by this inventory.
- CycloneDX SBOM and HIGH/CRITICAL vulnerability JSON, retained for seven days. A vulnerability finding or scanner/network failure fails the job; reports may be missing on scanner failure.
- Weekly schedule, manual dispatch, and relevant PR/push paths. Matrix capped at two simultaneous image jobs.

Limitations: Python transitive coverage is only as complete as the committed lists. WordPress plugins, other architectures, final built images, signing/attestation and deployment gates are follow-up work. Do not interpret this report as production certification. No required Foundation checks removed or weakened. Initial vulnerability findings may legitimately fail the candidate and must be triaged; do not bypass findings to merge.

## First scan and remediation pilot — 2026-12-07

Run 47864768410 produced valid reports and SBOMs for six digest-pinned images. Both Python declaration scans and inventory passed. Counts below are per image/package/advisory occurrence, not unique CVEs or verified exploitability:

| Image digest prefix | HIGH | CRITICAL | With fixed version |
|---|---:|---:|---:|
| WordPress 5514072b | 249 | 4 | 135 |
| WordPress 9b46af6a | 249 | 4 | 135 |
| WordPress CLI fc50189a | 25 | 0 | 25 |
| Python 191083cd | 54 | 0 | 7 |
| MariaDB official 3142de55 | 25 | 1 | 26 |
| MariaDB QA ae27b880 | 60 | 2 | 6 |
| Total | 662 | 11 | 334 |

All 25 CLI findings have reported fixes (Alpine packages); Python has seven fixable occurrences. WordPress Apache includes linux-libc-dev headers (158 per image) and libxml2; header findings require runtime applicability review, not blanket ignores. Official MariaDB 11.4.14 findings target Go stdlib embedded in gosu; updating OS packages alone does not remediate that binary. The already-reviewed third-party QA MariaDB 11.8.10 now has two critical gawk advisories without a reported fix; prior archived Scout results are not current clearance. Do not change its approved digest or switch database major versions without independent review and backup/restore compatibility tests.

The pilot builds disposable patched CLI (apk upgrade, restores www-data user) and Python (apt upgrade) candidates from the exact original bases, then checks executable startup without network and scans the resulting local image. It reports SBOM, scan JSON, image config ID and recipe; package mirrors are mutable, so this is an experiment, not a reproducible release or an immutable published replacement. No deployment, publication, AWS credentials or production change. The original image scans retain their failure threshold; pilot success is not approval to deploy. The job summary exposes finding counts and bounded critical CVE details in logs for triage. Remaining unpatched findings require vendor updates or individual documented applicability/mitigation review, not automatic suppression.

## Second scan — 47865811517

The CLI patch candidate passed with 0 HIGH/CRITICAL (25 removed); Python Debian candidate retained 47 HIGH (7 removed, no reported fixed versions). Original images remain unchanged. Added disposable Apache package-upgrade candidates, exact-version upstream CLI/Python tag discovery (resolved digest recorded before testing), and a MariaDB official pilot rebuilding gosu 1.20 from upstream commit 29b939aa5bd4dc588af765b8248f6e39150d2565 using Go 1.26.11. Its original published binary was built with Go 1.24.6 according to the upstream release. Compiler image digest and build metadata are recorded; source is pinned and Go module checksums verified. MariaDB pilot tests privilege drop and isolated temporary server startup/query without a network. No registry push or approved-image replacement. Upstream tags are discovery inputs only, not deployment pins. Python alternatives have basic runtime tests, not full application compatibility. No automatic promotion or vulnerability suppression. QA MariaDB critical gawk findings remain unresolved pending a vendor fix or independent review.

## Third scan — 47866607261

WordPress CLI and rebuilt official MariaDB passed with zero high/critical findings. Both Apache patches removed 135 occurrences each, leaving 116 HIGH and 2 CRITICAL (no fixed version reported). Python Debian patched: 47 HIGH without fixes; Bookworm alternative: 84 HIGH/2 CRITICAL; Alpine: 23 HIGH, all with fixes. Across the six original image references, tested candidates removed 328 occurrences (25+26+7+135+135); the QA MariaDB image remains unchanged. This is experimental, not deployed.

Pinned Go builder to the exact digest observed in the successful run. Added joint store compatibility for rebuilt MariaDB and patched CLI (original Apache retained), using real bootstrap, synthetic order, database check and SQL restore into a separate disposable database. This is not the full backup/file restore drill. Added five final Python image builds based on the exact discovered Alpine digest with apk upgrade, keeping application recipes otherwise intact. The intelligence test suite and per-image runtime checks run under restricted/no-network containers. Final application SBOM and vulnerability reports are emitted. No image is published; package mirror contents remain mutable and must be reviewed before release. Original image scans retain the same failure threshold. No production configuration changed.

## Fourth scan — 47867364536

Final Alpine Coordinator, AWS proxy, offline proxy and live proxy passed their smoke tests and Trivy scans with zero HIGH/CRITICAL findings. Intelligence failed the test suite because test_research_proxy_auth requires the openssl executable to generate ephemeral loopback TLS certificates; the Alpine runtime did not contain it. Do not skip those tests. Add a separate derived test-only layer with openssl and restore UID/GID 65532; leave the final application image unchanged. Record the test image ID and test output, and scan the original runtime independently even if application tests fail. Test layer is disposable and not a publishable runtime. The joint MariaDB/CLI store bootstrap, order creation, integrity check, SQL restore and cleanup steps passed in run 47867364536; artifact upload was still in progress at inspection. No deployment or replacement of approved digests. Remaining baseline scans retain their failure status and thresholds.

## Consolidation — 47867961898

All five Alpine final application images passed, including Intelligence (922 tests, 22 skipped under suite conditions, zero failures); patched CLI and rebuilt official MariaDB passed again. Foundation checks passed. Baseline images and unresolved Apache/QA MariaDB remain failed; no gate weakened.

The same successful jobs now seal their exact local images (not rebuilds) into seven independently downloadable Docker archives, with SHA-256 per file, image config ID, CycloneDX SBOM and Trivy report bound to that same ID, build recipe/evidence and run/attempt/checkout provenance. Only successful jobs can package; failed compatibility/scan cannot produce an approved bundle. A downstream job downloads all seven artifacts from this run and attempt, checks archive config identity, report IDs, absence of HIGH/CRITICAL, full file checksums and exact target set, then emits a consolidated index and checksum. Artifacts expire after 14 days. No registry publish or deployment. This is content integrity verification, not a signed identity attestation; no new write/OIDC permissions. Package mirrors remain mutable, so rebuilding later is not guaranteed bit-for-bit identical; retain and verify the exact archived bytes. A separate trusted publishing/signing and full rollout review is required before any deployment. Original images remain pinned and the overall scan can still fail while the candidate index passes.

## Archive verification and residual remediation

Run 47870033898 showed successful packaging for the first Python candidates. Original image scans still failed on actual findings. Strengthen the archive validator to check each uncompressed layer SHA-256 against the exact config rootfs diff IDs, including gzip layers and repeated/missing member rejection; add a negative test for altered layer bytes. Remove a redundant archive verification pass during sealing. Add disposable, separately scoped residual candidates: Apache upgrades and removal of linux-libc-dev only if apt simulation permits exclusively explicitly named development packages; QA MariaDB upgrades and replacing gawk with mawk only if no unrelated package would be removed. Validate PHP extensions or database startup, SQL dump/restore, and rescan without suppressions. This is an experiment; neither the approved QA MariaDB digest nor the operational WordPress images change. libxml2 without a reported fix remains a blocker. No production, registry or AWS writes.

## Residual build corrections — 47870736888

Both Apache residual builds were blocked by the removal guard: apt's observed plan removes linux-libc-dev, libc6-dev, libstdc++-14-dev and exactly four g++ compiler packages (g++, g++-14, g++-x86-64-linux-gnu, g++-14-x86-64-linux-gnu). Expand the allowlist to these exact seven names only; all other removals still fail closed. QA MariaDB inherited a non-root build user and apt failed with permission denied. Inspect and validate the original image user, use root for package installation only, restore the original effective user and assert it after building. Check package absence against a successful dpkg-query inventory instead of relying on a negated docker exit status. These are disposable candidates, not production changes; package dependencies or vulnerability scans may still block them. The four completed Python candidate jobs passed the strengthened layer validation at inspection; remaining jobs pending.

## Residual scan — 47871398418

Both Apache candidates built and passed PHP/Apache smoke checks after the reviewed development-package removal. Each fell from 253 to 88 HIGH/CRITICAL occurrences (87 HIGH, one CRITICAL; no reported fixed versions). Remaining critical libxml2 CVE-2026-6653 is still tracked as vulnerable/no DSA on Debian Trixie (https://security-tracker.debian.org/tracker/CVE-2026-6653). No suppression. The QA MariaDB candidate correctly refused to remove gawk because apt also proposed removing mariadb-server 11.8.10. Do not force package removal or edit dependency metadata. Retire that failed experimental recipe, retaining original strict baseline scans and evidence. Instead evaluate the official same-version MariaDB 11.8.10 Noble image with the previously validated gosu rebuild (record the resolved image digest; no operational pin change), test health and SQL restore with isolated network and no-new-privileges. Evaluate WordPress 7.1.5 PHP 8.3 FPM Alpine with patched packages and basic runtime checks; FPM is not a drop-in Apache replacement and needs a separate HTTP/reverse-proxy integration review before promotion. Both scans retain the same HIGH/CRITICAL threshold and run even after smoke failures if image build succeeds. No deployment or new write permissions.

## FPM and QA MariaDB integration

Run 47872106915: Foundation checks passed; official QA MariaDB and FPM Alpine alternatives completed with zero HIGH/CRITICAL findings and passed their respective smoke tests. Pin the resolved upstream base digests from that run. Seal the exact tested MariaDB QA and FPM images under a separate artifact namespace; verify and load them with the already-scanned CLI image in a downstream disposable store. Build and scan Nginx Alpine before use; record its resolved digest. FPM is not a drop-in Apache replacement: the temporary override removes the FPM host port, adds loopback HTTP, read-only shared files for Nginx, restricted PHP routing, and uses the Alpine www-data UID 82 for CLI file compatibility. Run real bootstrap, REST routing, config file deny test, and existing cart/checkout browser tests. Only after integration success seal Nginx and verify the separate three-image index. Existing seven-image index and baseline security gates remain independent. No production manifests, AWS, registry publishing, or permissions modified. Further deployment review (including full backup/file restore, proxy configuration and signing) remains mandatory.

## FPM checkout fixture correction

Static comparison of the new integration job with the existing Foundation browser_commerce lane identified a missing prerequisite before checkout: checkout-fixtures-ci.php creates Colombian shipping, synthetic legal pages and offline payment configuration; cart-fixtures-ci.php only creates the product and coupon. Apply the checkout fixture in the disposable store after the cart test. Match the stable lane's checkout accessibility and positive/negative test invocations, lint fixture/test files and preserve browser evidence even on failure. This is a confirmed missing prerequisite, not a claim that the in-flight FPM integration already failed. At inspection of run 47873640471 the official QA MariaDB and FPM bundle jobs passed; the integration was still waiting for its dependencies. No production changes or weakened scan thresholds.

## Full review — run 47874185843

Foundation checks and both candidate indexes passed; the FPM store integration passed with zero HIGH/CRITICAL Nginx findings, successful cart, checkout positive/negative at 320/768/1440 px, and checkout accessibility. Ten tested image archives are available, not deployed. The overall workflow remains failed on baseline and rejected experimental image findings. Do not suppress or merge on the basis of candidate checks alone.

Pin Nginx to the observed base digest, bake its tracked HTTP configuration into the scanned image instead of mounting an unsealed config, check the exact running config and negative HTTP cases (config backup, hidden file, PHP-like upload extensions), and test ordinary static delivery. Preserve the synthetic Compose override as evidence and bind its hash, config hash and exact store image identities to an integration receipt. The receipt hash is included in the sealed Nginx bundle's evidence. A final independent job verifies the two exact same-run indexes and receipt, verifies the Nginx archive again and emits one ten-image index. Add trigger coverage for application source and integration dependencies so source-only changes cannot silently skip this workflow. The base scans and strict thresholds remain unchanged. No signing, deployment, registry write or production config change; the generated index is CI evidence, not rollout authorization. Rebuilding with mutable apk mirrors still does not ensure bit-for-bit reproducibility.

## Offline promotion coverage ledger

Inspect actual tracked Compose/Dockerfile references, not just the ten clean candidate images. Eleven recipes have literal external image pins: five Python final runtime candidates, three Compose architecture migrations and three derived images (QA bootstrap CLI and two research workers). The latter must be rebuilt/scanned/tested as final images, and the root store still needs an FPM integration run with MariaDB 11.4 rather than only 11.8 QA. The unified release-evidence job now emits a checksum-bound promotion-plan.json with path-level mapping to exact candidate archives, missing registry manifest digests and explicit blockers. Any unmapped recipe, changed source pin, incomplete candidate index or mismatched run fails closed. Tests cover the negative cases. No actual publishing or deployment, no substitution of local image config IDs for registry manifest digests, no relaxation of baseline gates. The plan is restricted to tracked literal external references, not a comprehensive deployment inventory; signing and protected release approval remain prerequisites.

## Root-store candidate recovery coverage

Review of run 47877925708: Foundation checks and seven-image index passed; all fourteen completed failures at inspection were strict scans of the six operational original pins or eight rejected experiments. Do not suppress findings or treat historical alternatives as approved. The separate root-store recovery job uses exact verified archives for MariaDB 11.4, FPM, CLI and Nginx, checks the same-run HTTP integration receipt and Compose override, and rehearses the existing quiesced database/files snapshot into a fresh disposable project with synthetic order, file and HTTP/REST checks. It is restricted to a hosted runner and local Docker, with no backup data or credentials uploaded. This is a separate required review item before root-store promotion, not a successful test until its CI completes. No registry, production or AWS writes; no security gate relaxation.

## Derived images, local verification and rollback coverage — 2026-12-07

The latest remote run before these uncommitted changes was 47879300774 on `3a580a1d8673cd8e0c19025ec66d822458509ba2`. Its base six pinned-image scans and eight rejected remediation/alternative scans failed at their strict thresholds; the Python application matrix, MariaDB/FPM candidate jobs, FPM/Nginx storefront integration, seven-image consolidation, root-store 11.4 database/files restore and general CI suites passed. This run does not validate changes made after that SHA. The rejected experiments remain explicitly documented and manually dispatchable with the original HIGH/CRITICAL exit threshold; moving them out of every PR run is workflow scope control, not a claim that their findings are fixed. The six operational baseline scans remain blocking.

Local builds used pinned source-image digests and synthetic inputs; no image was pushed. Trivy 0.77.0 produced CycloneDX and vulnerability reports for seven final local candidates, and report/SBOM image identities were independently checked against Docker config IDs. All seven had zero HIGH/CRITICAL findings in this scan:

| Local final candidate | Docker config ID | HIGH/CRITICAL |
|---|---|---:|
| WordPress PHP 8.3 FPM | `sha256:ac93517f14f050cd52008f8f68f701be55ece81dffab569f27883ad55dd880a6` | 0 |
| WordPress CLI | `sha256:5a55602d0bb0094ca61fab27aa2f9d049d729091f73be5c6eb1c8dc1adbd630a` | 0 |
| BQI WP-CLI derived image | `sha256:6550ae61042c1584c7123492aaa3335f536fef0f439d0ac0997fbc3363c80b94` | 0 |
| Research fixture worker | `sha256:ea5f4d45663abd666117eb9df8762ed278d24f45ce29979789ddec7b4840f3fe` | 0 |
| Research live worker | `sha256:622606e2eb79ba7fed63113ddff30bdb5c69b89ae690485bc87c6e4da1797288` | 0 |
| MariaDB 11.4 with rebuilt gosu | `sha256:02c1732014e38e02822128ecf71205f929c32366cb654d75c1f55e9e2d0bea41` | 0 |
| Official MariaDB QA 11.8 candidate with rebuilt gosu | `sha256:0cf2508fc5b050c8b7826c6df43dce15751ae56119006d2cbcc1034c35e2fb63` | 0 |

The CLI candidate passed PHP/WordPress version, extension and `wp --info` checks. Both worker images passed restricted read-only/non-root container checks for plugin versions, WordPress 7.1.5, PHP 8.3, entrypoints and fixture/live separation. Both MariaDB candidates passed isolated startup, health, synthetic SQL dump/restore and integrity checks; gosu privilege drop was verified. The scanner database is runtime-updated, and the JSON/SBOM artifacts live only under `%LOCALAPPDATA%\Temp\opencode\security-remediation-assets\scan-evidence`; local Docker config IDs are not registry manifest digests or publishable provenance.

`bci fast` passed all 90 BCI unit tests and the remaining static checks with Node on PATH. The three Compose overlays resolved using synthetic values; their network, port, mount, UID/GID and resource contracts passed. The dedicated candidate-bundle/scan-summary suites, Python compilation, `git diff --check`, actionlint 1.7.12 and ShellCheck warning-level checks passed. The worker smoke scripts intentionally require a real GitHub-hosted runner; their full database, paginated fixture and live-reader/proxy suites have not been represented as local passes.

The root-store restore rehearsal now adds a rollback leg: after testing the fresh FPM restore, it restores the same synthetic DB/files snapshot into a separate project using the original Apache/MariaDB Compose stack, verifies the marked WooCommerce order, file, HTTP and REST route, and removes all three disposable projects. Hosted run 47895982235 on `e80ffe7` did not reach the restore: `bci-store-prepare` stopped during Compose interpolation because the root recovery job had not exported the four candidate image variables required by its overlay. The correction below supplies the exact same-run tags; rollback remains unverified until a later hosted run completes the full job.

Remaining blockers: no authorization exists to replace operational pins, publish images, or deploy; therefore no registry manifest digests are recorded and the original scans must keep failing until the affected pins are separately reviewed and authorized for replacement or remediated upstream. Package mirrors remain mutable. Run 47895982235 did not produce the complete 13-image release index: derived image contract tests failed and the root restore did not start. No AWS, production configuration, registry or permission changes were made.

## Post-push guard correction — 2026-12-07

Run 47895420482 on `14dc2f44f3cf8b54019d9858e25e9fe4bbcb4ef0` exposed a real offline-contract failure: the existing research image-pin test only recognized literal `FROM image@sha256:...` lines, so it rejected the newly parameterized `FROM ${WORDPRESS_FPM_IMAGE}` and `FROM ${WORDPRESS_CLI_IMAGE}` even though both Dockerfiles default those arguments to digest pins. The test now resolves Dockerfile `ARG` defaults and rejects undefined, duplicate or mutable image arguments. All four research image-pin tests passed locally, and the hosted offline validation on `e80ffe7` passed; the original failed run remains part of the history and is not relabeled.

## Exact-SHA hosted validation and diagnosed follow-ups — 2026-12-07

Foundation Full CI run 47896068643 passed on `e80ffe7b503a7f90e2253784b1a9728cbb831f29`, including all six parallel validation lanes and the `checks` gate. Serial lanes were skipped; this was Full CI, not the optional `control` measurement.

Security workflow 47895982235 on the same SHA passed candidate inventory, the seven-image and extended candidate-index verification, FPM/Nginx HTTP + WooCommerce REST and browser integration, and other candidate build/smoke/scan jobs. The six original pinned-image scans still failed at the unchanged HIGH/CRITICAL threshold on real findings. The three derived images built and all scanned with zero HIGH/CRITICAL findings, but the hosted runtime suite stopped in the live-worker nested TLS test: it inspected the original MariaDB registry digest even though this job had loaded and tested the same-run candidate under `bakata-candidate-mariadb:local`. Consequently no derived image bundle or complete thirteen-image release index was sealed. The live-worker harness now passes the exact database image used by its smoke run to the nested TLS test, which validates the allowed candidate or baseline reference before inspecting it.

The root-store FPM recovery job also stopped before bootstrap: Compose required four `BAKATA_CANDIDATE_*_IMAGE` values that the job had not exported. The job now exports the exact verified MariaDB, FPM, CLI and Nginx local tags before invoking the shared store preparation action. Both fixes pass local `bci fast` (90 BCI tests), actionlint, Python compilation, Compose candidate contracts, inventory validation, `git diff --check` and warning-level ShellCheck. These follow-ups are not hosted-validated until CI completes on their new SHA. No images were published and no deployment was performed.

## Hosted verification of derived images and root rollback — 2026-12-07

Foundation Full CI run 47899407515 passed on PR head `dfc23da33491b0770bc79280c52067ea7e0765da`, including the required `checks` gate.

Security run 47899393589 completed against synthetic PR merge commit `a734417a138d14ebe5479973002ea747b21631f1` (whose second parent is the PR head above). The corrected derived-image contract and root restore/rollback jobs passed. All three final derived WordPress images were built from verified same-run candidates, runtime-tested, SBOM-generated, scanned without suppressions and sealed. The root candidate store restored the synthetic DB/files snapshot to FPM and rehearsed rollback to the original Apache stack. FPM/Nginx storefront, WooCommerce REST, cart, checkout and accessibility integration also passed. The three candidate indexes and consolidated release evidence were independently verified. In total, the sealed candidate index contains 13 linux/amd64 images, all with zero HIGH/CRITICAL findings in their candidate scans.

The overall security workflow correctly remains failed: each of the six unchanged operational pins still fails the unchanged HIGH/CRITICAL gate. Trivy's run summaries report package/advisory occurrences (not unique CVEs or exploitability):

| Operational pin | HIGH | CRITICAL | With fixed version |
|---|---:|---:|---:|
| QA MariaDB `ae27b880` | 60 | 2 | 6 |
| Official MariaDB `3142de55` | 25 | 1 | 26 |
| Python `191083cd` | 54 | 0 | 7 |
| WordPress `5514072b` | 249 | 4 | 135 |
| WordPress `9b46af6a` | 249 | 4 | 135 |
| WordPress CLI `fc50189a` | 25 | 0 | 25 |
| **Total** | **662** | **11** | **334** |

The critical details remain material: QA MariaDB reports gawk CVE-2026-40468 and CVE-2026-40469 without fixed versions; official MariaDB reports Go stdlib CVE-2025-68121; both Apache WordPress images include critical libxml2 CVE-2026-6653 and linux-libc-dev findings. No finding was suppressed and no operational pin was changed.

Artifact `consolidated-release-evidence-47899393589-1` contains the 13-candidate index and path-level promotion plan. Its `SHA256SUMS` verified locally: `index.json` SHA-256 `8e055e6f63f3bad2c14462ec56e2569d35fc1d8a20ee6f7359163609ffbe605a`; `promotion-plan.json` SHA-256 `fb5f381ac3492196b779358362bbaf56b46a7108abf92cd804fc1983c7764d07`. The plan maps 11 tracked recipes, but is explicitly `blocked-pending-reviewed-promotion`; registry publication and deployment are false, and all 26 candidate registry-manifest-digest slots are null. The CI source is a synthetic PR merge commit, so the plan itself requires revalidation on a reviewed release commit. Local image IDs and archive hashes are not registry manifest digests or publication authorization.

No images were published; no deployment, AWS change, permission change or merge occurred. The remaining blockers require authorized operational-pin replacement or upstream remediation, trusted signing and immutable registry digests, review on a protected release commit, and a separate operational migration/rollback approval.

## Registry, signing and promotion proposal — 2026-12-07

Foundation Full CI retry 47901365628 passed on the exact current PR SHA `8d0a1e0f3e7acfe0fb3ee7998e7301566e6c5cec`; all six parallel lanes and the `checks` gate succeeded. The earlier retry, 47900677947, ended `startup_failure` before jobs started and is not a pass. This validates Foundation CI only: the PR's pull-request workflow runs were still queued at inspection, and the security workflow's six original operational image scans remain intentionally failing. The PR is open and has no review approval.

### Preferred destination and current registry constraints

For a later authorized promotion, prefer **private Amazon ECR in `us-east-1`** for all 13 unique candidates, subject to confirming that every eventual consumer can authenticate. It keeps the artifacts private, is in the region of the existing research registry, supports immutable tags and digest-addressed pulls, and has an existing GitHub OIDC pattern to adapt. Do not expose these candidates through a public registry merely to avoid authentication work.

Read-only inventory found three existing research ECR repositories: coordinator (2 images / 126.3 MiB), database (1 / 99.5 MiB), and worker (1 / 115.1 MiB). All three use immutable tags, scan-on-push and AES256 encryption. None has a repository policy or lifecycle policy. The coordinator scan sample was BASIC; neither BASIC nor ECR scan-on-push replaces the strict Trivy gate. These repositories do not constitute destinations for all 13 candidates.

The deployed `BakataResearchImagePublisher` trust is restricted to the `openCode` branch. Its policy covers the worker, database and coordinator repository ARNs, with an optional research proxy-fixture repository; `.github/workflows/research-image-publish.yml` is a manual, synthetic-fixture publisher limited to that branch. It is not an authorized or sufficiently scoped publisher for this promotion. Do not broaden it in place. If approved, create a separate publisher role/workflow whose OIDC trust names only the protected release ref (and approved GitHub Environment), whose write actions target only the enumerated candidate repositories, and which has no image-delete, IAM, deployment or unrelated AWS permissions. Require `contents:read` and `id-token:write` only in that publishing job; do not use long-lived AWS keys.

GHCR is a possible alternative only after its package inventory, ownership, access model and billing are reviewed. The current GitHub token has no `read:packages` scope, and the package inventory request returned 403; this is an access limitation, not evidence that packages or permissions are absent. Do not create or publish packages to work around it.

### Proposed authorized release sequence

1. Obtain explicit approval for the destination, repository layout, AWS resource/role changes and the operational migration window. Protect the release branch and require review plus an environment approval; keep pull-request jobs read-only and unable to assume the publishing role.
2. On the reviewed release commit, rerun the security workflow and Full CI. Require successful candidate builds, exact 13-image inventory, FPM/Nginx + MariaDB 11.4 integration, derived-image checks, backup/restore and rollback, and zero HIGH/CRITICAL Trivy findings. The existing 47899393589 evidence came from synthetic merge commit `a734417a...` with PR parent `dfc23da`; it is not release-commit provenance.
3. Publish only the exact, sealed archive bytes from that successful run. Use a unique release tag in an immutable ECR repository, then record the ECR manifest digest. Pull each image by `repository@sha256:...` and verify manifest, platform and runtime config identity against the sealed candidate; local Docker config IDs and archive hashes are not registry manifest digests.
4. Attach CycloneDX SBOM and vulnerability evidence to the registry digest; generate signed build provenance bound to the reviewed source SHA, workflow identity, run/attempt and archive hash. Sign the exact image digest with AWS Signer/Notation (or an approved equivalent), then verify signature identity, provenance, SBOM subject and strict Trivy results from the registry digest before any pin changes. AWS documentation states there is no additional AWS Signer charge when used with ECR.
5. Only after separate deployment approval, update all 11 tracked recipes to immutable `repository@sha256` references and perform staged migration: QA first, then other approved consumers. Keep an audited release manifest of old/new pins and evidence. Retain the previous images and configuration for rollback; a rollback to the vulnerable originals is an availability recovery, not security remediation.
6. For each authorized cutover, take and verify a complete database and WordPress-files backup, restore it into the candidate stack, check health/HTTP/REST/cart/checkout and monitoring, and rehearse restoration to the original stack. The synthetic hosted FPM restore and Apache rollback passed, but no real operational backup was accessed or migration performed. After promotion, rerun strict scans on the exact final registry digests; reject or roll back any HIGH/CRITICAL result without suppressing it.

The two Compose architecture migrations (root and QA/Lightsail) require FPM/Nginx review, port/network/routing and UID checks; all three derived images require their final-image validations. Keep the production proxy and database/data paths under the existing deployment/change-control review. Do not treat the candidate success as authority to update any current pin.

### Order-of-magnitude cost estimate

The 13 GitHub Actions candidate-bundle artifacts total 1,088,759,576 bytes (about 1.014 GiB of downloadable bundles). This is a sizing proxy only: ECR stores OCI layers, can deduplicate shared layers, and the exact registry storage plus signatures/attestations must be measured after an authorized push.

| Item | Estimate / caveat |
|---|---|
| Private ECR storage | At AWS's published $0.10/GB-month, the artifact-size proxy is about **$0.11/month** for one retained copy of the 13 candidates; actual layer storage, signatures, extra rollback releases and retention policy change this. |
| ECR ingestion and same-region AWS pulls | No charge for data transfer in; AWS documents same-region transfer to AWS compute as free. Pulls to non-AWS or cross-region consumers may incur transfer charges; volume and consumer locations are not yet inventoried. |
| Optional Amazon Inspector enhanced image scans | At the published US East example rate of $0.09 per newly pushed image, 13 initial scans are about **$1.17**. Continual rescanning, retained-image counts and the account's existing Inspector coverage can change the bill. Keep strict Trivy scanning regardless. |
| AWS Signer with ECR | **$0 additional** according to AWS Signer pricing documentation; ECR storage/transfer still applies. |
| GHCR alternative | Not estimated: private-package storage/transfer is quota- and owner-plan-dependent, and the current token cannot inspect the package owner/account or inventory. |

Sources: [Amazon ECR pricing](https://aws.amazon.com/ecr/pricing/), [Amazon Inspector pricing](https://aws.amazon.com/inspector/pricing/), [AWS Signer pricing](https://docs.aws.amazon.com/signer/latest/developerguide/Welcome.html), and [GitHub Packages billing](https://docs.github.com/en/billing/concepts/product-billing/github-packages).

**Authorization still required:** replacement of operational image pins; creation/configuration of ECR repositories and a release-only OIDC publisher/signing trust; any GHCR access grant; registry publication and signing; real backup/migration/rollback; production deployment; and PR merge. No such action was taken. The current evidence is suitable for review of the remediation and promotion proposal, not an approved production release.

## PR-head candidate verification — 2026-12-07

Security workflow run [47904494211](https://github.com/donardi-1997/bakata/actions/runs/47904494211) completed for PR head `aea260bd0fe55370a7b324e5edd2205ed96c1fd6`. Its workflow checkout/source commit is synthetic merge `01601f9e2cf107d2ceeb0c434bf627a2b5ca47c4`; treat the artifacts as exact PR-candidate evidence, not as provenance for a reviewed release commit.

All 13 candidate artifacts passed the workflow's independent consolidation checks. The same run passed the FPM/Nginx storefront and WooCommerce REST integration, cart and checkout positive/negative browser scenarios at 320/768/1440 px, accessibility checks, all three derived WordPress image builds/scans, and the synthetic FPM backup/restore plus Apache rollback rehearsal. The required Foundation `checks` gate also passed in PR run [47904494289](https://github.com/donardi-1997/bakata/actions/runs/47904494289). Local `python scripts/bci.py fast` passed all 90 BCI unit tests and the static security, dependency, design, Compose and workflow checks.

The security workflow's overall conclusion remains **failure by design**: exactly the six still-referenced operational image scans fail their unchanged HIGH/CRITICAL threshold. Independently downloaded Trivy reports from this run total 662 HIGH and 11 CRITICAL findings (per-image counts match the table above). Candidate validation does not make those pins safe, and no report or threshold was suppressed. Their replacement still cannot be completed safely until the exact candidates have reviewed immutable registry manifest digests; CI archive hashes and Docker config IDs are not pullable registry digests. The downloaded promotion plan records all 26 recipe registry-manifest-digest slots as null and publication/deployment authorization as false. No image was published, no operational pin or AWS resource/permission was changed, and no deployment or merge occurred.

This run closes the remaining hosted implementation gaps in the derived-image and root-store rollback drills. It does not close the external release gates: protected/reviewed release commit, authorized private-registry destination and trusted signing/provenance, exact digest publication and rescan, approved operational manifest migration, and a separately authorized real backup/cutover/rollback.

## Auditor P1: make security part of the protected `checks` gate

### Reproduction and current protection

On 2026-12-07, the `main` branch-protection API reported the sole required status context as `checks` from the GitHub Actions app (`app_id: 15368`). It had zero required approvals, code-owner review disabled, and no restrictions; the repository rulesets API returned no rulesets. The required `checks` job in `ci.yml` depended only on the six Foundation lanes.

That gap was reproduced on PR head `26a2ecd3cc989d89e47b2901beaee13158d3831d`: security run [47908904230](https://github.com/donardi-1997/bakata/actions/runs/47908904230) failed its six strict operational-image scans, while Foundation Full CI [47908922705](https://github.com/donardi-1997/bakata/actions/runs/47908922705) and its protected `checks` job passed. The security workflow's `pull_request` and `push` triggers were path-filtered, so some changes had no security run at all.

### Implemented fail-closed wiring

- `ci.yml` now invokes `security-supply-chain.yml` as a reusable workflow for every Foundation run; the security workflow no longer has path-filtered PR/push triggers. This makes a missing or omitted security workflow a failed/missing dependency, not an implicit pass.
- The stable required job name remains `checks`. Its exact `needs` set now includes the six Foundation lanes and `security_validation`; `bci_gate.py` rejects missing, extra, failed, skipped, cancelled, malformed, or duplicate-key results.
- The security workflow's final `security-gate` uses `always()` and requires the exact result set of all 14 security jobs. It downloads the expected scan/SBOM reports, three candidate indexes, consolidated release evidence, browser evidence, and restore/rollback evidence. It validates run identity, inventory-to-report binding, report/SBOM schemas and counts, all SHA-256 manifests, and the source/run binding. Any HIGH/CRITICAL finding, missing or unexpected artifact, checksum mismatch, skipped job, or malformed evidence fails the gate.
- Scan jobs and their thresholds are unchanged. The current six vulnerable operational pins therefore continue to fail; no result is translated into success and no finding is suppressed.

### GitHub configuration and authorization

No branch-protection or ruleset edit is needed for the implementation: preserve the existing required context `checks` from GitHub Actions (`app_id: 15368`). The required job now depends on security, so its success is the aggregate security approval. This PR does not change any GitHub protection setting.

There is a separate trust-boundary gap: a PR can currently edit the workflow/gate code it is meant to validate, because code-owner review is disabled and zero approvals are required. To prevent a contributor from weakening the gate in the same change, the repository owner should authorize and configure:

1. A `CODEOWNERS` entry covering `.github/workflows/ci.yml`, `.github/workflows/security-supply-chain.yml`, `scripts/bci_gate.py`, `scripts/security_gate.py`, `scripts/bci_parallel.py`, and `docs/ci/required-step-manifest.json`, assigned to an independent security/CI owner or team.
2. On the `main` branch protection or an equivalent ruleset, `require_code_owner_reviews: true` and at least one required approving review (with stale-approval dismissal considered for changes after approval).

The required reviewers/team and any protection-rule change need repository-owner authorization. Do not add a second similarly named status context: `checks` is the single stable required context. `strict` freshness policy is independent of this P1 and remains unchanged.

### Local closeout and exact remaining blocker — 2026-12-07

No hosted CI was dispatched for this closeout. Existing evidence from run `47908904230` was downloaded and evaluated locally with the new gate: it rejected the unsuccessful `images` job and all six operational reports, reproducing **21 reports, 662 HIGH and 11 CRITICAL**. The other 13 security jobs and all candidate/index evidence were successful and correctly bound to that run. No candidate image was rebuilt or rescanned.

The protected-branch API still reports exactly one required context, `checks` from Actions (`app_id: 15368`), and no repository rulesets. A repository-wide workflow inventory found only `.github/workflows/ci.yml` job `checks`; `bci_parallel.py --check` now enforces that uniqueness so a second Actions job cannot accidentally or deliberately satisfy the protected context. The workflow remains path-unfiltered; CI calls the reusable security workflow unconditionally; `checks` and `security-gate` use `always()` and exact dependency/result sets. `workflow_dispatch` executes the security gate; only the independent scheduled invocation skips that PR/CI aggregate. Tests reject skipped/failed jobs, forged outputs, missing/extra artifacts, duplicate JSON keys, cross-SHA indexes even with refreshed checksums, mismatched consolidated entries, and a promotion plan that claims publication/deployment authorization.

The earlier full local `bci fast` passed 108 tests. After the final provenance/uniqueness hardening, the three affected suites passed locally (40 tests), as did `bci_parallel.py --check`, Python compilation, YAML parsing and `git diff --check`. These are local checks, not a new Full CI result.

ECR promotion remains prepared as a documented, non-executed release sequence in “Registry, signing and promotion proposal” above: private immutable ECR repositories, exact sealed archive bytes, recorded registry manifest digests, digest-based pull/rescan, and trusted provenance/signature verification before any operational pin migration. No publisher workflow/role or AWS permission was created or invoked. The exact remaining blocker is owner authorization for the ECR destination and narrowly scoped release-only OIDC/signing trust, followed by publication to obtain registry digests; CI archive/config hashes cannot substitute for those digests. Until that authorization exists, the six operational pins cannot be safely replaced, so the security aggregate and protected `checks` must remain red rather than be bypassed.

## Eight-lane integration candidate (2026-12-11)

Reconciled against main `91261c28dd71c2a8dbdc15af36ca4264904e17c8`. Retains the 82 existing named functional steps and all eight serial counterparts; the reusable security workflow is a ninth logical dependency of the protected `checks` gate, with an exact successful result required and no conditional bypass. Security runs once before the optional functional serial replay, not twice (artifact names and the benchmark remain functional-only). The manifest binds both workflow SHA-256 digests. Static checks reject extra protected contexts, altered security calls, job inventories, and unreviewed reusable workflow bytes. This is the `foundation-eight-security-candidate-v1` CI-only candidate; the existing V1/V2 exact-source release resolver intentionally rejects it. GitHub reports expanded reusable matrix job names rather than a single `security_validation` job: release/BPR/Control/Census evidence admission, exact matrix inventory and source binding need a separate reviewed contract before integration to main. No operational pin replacement, publication, OIDC/IAM change, signing claim or deploy authorization. Six historical vulnerable pins and actual current inventory must be revalidated; no waiver of HIGH/CRITICAL. Hosted Full CI and review remain mandatory. Do not merge #288 into a release ref on the strength of this checkpoint.

### Candidate refresh after hosted scan 48794486033

All eight functional lanes passed; the six operational images and two MariaDB alternatives failed the strict scan. Both Ubuntu 24.04 MariaDB alternatives reported 2 HIGH findings (libc6/libc-bin, fixes available) and zero CRITICAL. This revision upgrades only those installed packages via the distribution repository in the isolated candidate build, records the actual installed package versions in the evidence and sealed bundle, and retains the pinned MariaDB base, gosu source/compiler, runtime checks, SBOM and unsuppressed severity gate. Package repository resolution is time-dependent; the resulting tested archive and digest, not the recipe alone, are the promotion identity. No claim of remediation until new scans succeed. Control's cross-contract tests now distinguish the eight functional lanes from nine logical aggregate dependencies and explicitly reject the unadmitted candidate marker even with green synthetic jobs. No release resolver or runtime authorization changed. Do not repeat the old SHA, publish images, migrate pins or merge before the remaining gates pass.

### Expanded security-job evidence contract (preparation only)

The staging branch introduces `scripts/bci_security_provenance.py` and offline regression tests, with the six complete operational pins explicitly recorded in the source manifest and compared to the actual inventory inside the security inventory job. The authenticated exact-source resolver checks the primary and reusable workflow hashes and graph, and the candidate attempt inspector expects every expanded required job, exact run/attempt/SHA, unique names and IDs, and a complete API response; optional serial results must be consistently skipped or successful. GitHub's observed 100-character local matrix label truncation is modeled exactly (not accepted by a broad prefix match). Full digest identity is established separately through the inventory and security gate, not the truncated job label.

This is an isolated preparation checkpoint, not wired into BPR, Control, Census or any release authority. Existing V1/V2 admission remains unchanged and rejects this marker. The returned receipt always denies release and publication. Before admission: review actual completed positive evidence from the new graph, latest-run/main ancestry semantics, source and artifact provenance, consumer packaging, and all deployment gates. No operational pins, AWS/IAM, publication or deployment changes.

### Mercado Pago sandbox coverage checkpoint

Run 48795867579 produced all thirteen sealed candidate bundles, three subgroup indexes, successful FPM integration and root restore, but final consolidation rejected the newly tracked `infra/mp-sandbox/compose.yaml`. Its three existing pins now have an explicit local-only architecture migration rule with four candidate targets, isolation, credential, restore and synthetic checkout/refund gates. The promotion plan test now enumerates actual tracked recipes rather than relying only on a copy of RULES, so future unmapped paths or changed pins fail during fast validation. The rule is planning only; no Compose modifications, no provider requests, no sandbox/production deployment or registry publication. Historical strict scan totals for that attempt: 21 reports, 823 HIGH and 17 CRITICAL, all findings in the six existing operational image reports. Do not claim consolidated release evidence until the corrected exact-source run passes that job; the aggregate must remain red until old pins are remediated.

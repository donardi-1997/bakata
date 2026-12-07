# Supply-chain security — initial offline / public-registry candidate

This independent PR adds a read-only security workflow. It never assumes AWS credentials, executes scanned containers or deploys. Trivy v0.77.0 Linux amd64 release is pinned to the SHA-256 reported by upstream GitHub release asset metadata: https://github.com/aquasecurity/trivy/releases/tag/v0.77.0. This is checksum verification, not a verified signature or attestation. The advisory databases remain updated at runtime.

Scope:
- Exact declared versions in the coordinator hashed lock and AgentCore pilot requirements; normalize to requirements.txt without dependency resolution or installation. SBOM coverage is checked against every declared component.
- Unique digest-pinned external images referenced by tracked Dockerfiles and Compose manifests; scan linux/amd64 remotely. Local build output tags are excluded explicitly. The inventory fails closed for an unknown mutable external reference. Inline workflow-only image references and built application images are not scanned by this workflow.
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

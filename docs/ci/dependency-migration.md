# BCI-03 dependency and cache migration

Implemented: reusable local action `.github/actions/bci-qa-dependencies`
uses the committed npm lock, exact Node runtime and pinned setup-node action.
Caches npm downloads keyed by lock (not node_modules, secrets, DB or browser
profiles); npm ci verifies integrity and lifecycle scripts are disabled.
The independent BCI workflow exercises this action and checks lock drift.
No browser binaries are cached yet. Static tests validate npm HTTPS registry
tarballs/SHA-512, existing coordinator Python hashes and Compose image
digests. This is format/integrity input validation, not a provenance audit.

Existing main already pins WordPress 7.1.5 and WooCommerce 11.3.1 in Compose
and bootstrap verifies their versions; Docker images are digest pinned there.
The coordinator lock is already installed with --require-hashes --no-deps.

Remaining migration (not silently replaced with guessed hashes):
- dropify-catalog-validation.yml and research-image-publish.yml download
  WooCommerce latest-stable.zip. Obtain exact 11.3.1 public ZIP, verify
  trusted provenance, record SHA-256, and update both consumers together.
- Dropify sandbox scripts use mutable WordPress/MariaDB tags: migrate to
  verified architecture-compatible digests and run isolated fixture tests.
- Test-only moto/boto3 ranges in research workflows: resolve complete
  platform-compatible lock with hashes; do not reuse coordinator lock as
  if it included Moto.
- research-dashboard-browser.yml uses npm install --package-lock=false:
  replace with the reusable locked action after RC2 lands, install
  Chromium separately, rerun dashboard tests.
- Foundation checks already use npm ci; adopt the same cached action after
  RC2 lands, then measure cold and warm timings. Keep all suites intact.
- research-image-publish.yml pulls mariadb:11.4; pin reviewed upstream
  digest before publication. Never publish images as part of BCI-03.

The public Dropify 4.7.3 ZIP has an existing SHA-256 check; preserve it.
No existing workflow or production dependency was changed. The cache pilot
can add time on a cold run; savings in the main CI remain unmeasured.

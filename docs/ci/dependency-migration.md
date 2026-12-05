# BCI-03/04 — Dependency integrity and cache strategy

## Integrated

The reusable action `.github/actions/bci-qa-dependencies` installs the
committed QA npm lock with exact Node and Chromium versions. It validates
lock identity, exact direct versions, approved HTTPS npm tarballs and SHA-512
integrity before `npm ci --ignore-scripts`. It caches npm download artifacts,
not `node_modules`, then restores Playwright Chromium by an exact
OS/architecture/lockfile key. Browser cache saves are restricted to a
protected `main` ref. `research-dashboard-browser.yml` uses the same action.

`services/intelligence/compose.ci-cache.yaml` supplies a CI-only BuildKit GHA
cache for the pinned fixture/scheduler Docker build. It is an override, not
part of the default Compose project. The project scope is explicitly versioned;
cache metrics are emitted as hit/miss markers and actual cached-layer counts.
Cache content contains only package/build layers, never secrets, test data,
database volumes or user/browser profiles.

The primary WordPress and MariaDB Compose images and
`services/intelligence/Dockerfile` bases are digest-pinned. The dependency
contract tests prevent drift in the npm lock, hashed coordinator Python lock,
Compose images and Dockerfile bases. We intentionally do not cache `pip`
because mandatory host tests do not install that requirements set.

## Remaining supply-chain observations

The specialized, manual `research-image-publish.yml` and Dropify sandbox
workflows still download public `woocommerce.latest-stable.zip`; the publisher
also resolves `mariadb:11.4` before tagging its output by digest. Their runtime
inputs are not used by the mandatory BCI Full CI image build. Migrating these
publication/rehearsal paths requires a reviewed exact public WooCommerce
archive digest and architecture-specific MariaDB manifest digest. Do not guess
those values or publish images as part of a CI optimization.

The Dropify rehearsal installs a version-ranged Moto/boto3 emulator in an
isolated temporary venv. It is not a dependency of the protected Full CI
workflow. If it is promoted into a required path, first generate/review a
complete platform-compatible hashed lock, then update the consumer and
`scripts/bci_dependencies.py` together. Static pin checks are not provenance
or vulnerability scanning.

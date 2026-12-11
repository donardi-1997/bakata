# CI registry resilience — candidate, 2026-12-11

The #631 Foundation and catalog runs encountered Docker Hub auth timeouts and HTTP 500, while offline unit tests passed. AWS read-only inventory confirmed 13 existing immutable runtime repositories; mariadb, mariadb-qa, wordpress-cli, wordpress-fpm, intelligence and nginx each had zero images. Runtime candidates and CI dependency mirrors are distinct; do not publish unreviewed base images into the runtime repositories.

Immediate mitigation: hosted Linux/X64 CI prefetches existing literal Compose pins and the PHP test pin. Only recognized transient network/5xx pull failures are retried, maximum three attempts per reference, 90 s per pull, delays 2/5 s. No retry for authorization, rate limits, missing manifests or digest mismatch. No retry of application tests or startup. Browser preparation pulls before parallel bootstrap (intentional resilience/latency tradeoff); existing bootstrap remains unchanged. The Python/buildx and legacy catalog tag pull paths are not covered by this increment.

Proposed CloudFormation registry-only template: infra/ecr/ci-mirror-registry.json, five private immutable repos under bakata/ci-mirror/, scan-on-push and retain; no IAM or lifecycle expiry. No resources have been created. Review a separate change set before execution. Do not use the runtime candidate publisher or grant PR code AWS access.

Initial mirror inputs (source manifest pins, not ECR receipts):
- mariadb@sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5
- wordpress@sha256:5514072bf6fadd563e98959724880fbc0afb99455a8644e878d373aabf7706d5
- wordpress@sha256:fc50189ac8d3256891d0d964f8d80cf62189eb6262f53c7fd8bfc40debd71029
- php@sha256:a59cecda6bd7ba9b117d3f1047963fdd6e04f8a87012401831ef3caf44324f9a
- python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b
- BuildKit: current setup-buildx default is a mutable tag; obtain/review a linux/amd64 digest before mirroring.

Publication gate: trusted operator resolves platform manifest, verifies source digest and config/layer identities, copies with digest preservation, validates ECR manifest and independent pull, records SBOM and vulnerability scan (existing strict release criteria unchanged). No release authorization. Pin exact verified ECR references only after receipts exist. Trusted read-only CI access requires its own reviewed OIDC trust scoped to protected ref/environment, no push/delete/deploy. Unreviewed PRs keep public pinned pulls; do not hand them ECR credentials. A cache of public bytes without AWS credentials can be evaluated separately with digest verification; no private runtime artifacts in PR caches. No implicit fallback on authentication or integrity failure. Full native CI on exact migration SHA before adoption.

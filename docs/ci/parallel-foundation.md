# BCI-01/05/06 — Full CI topology and fail-closed aggregate

> **Histórico.** Describe seis lanes; hoy son ocho. Vigente: `.github/workflows/ci.yml` y [foundation-topology-contract.md](foundation-topology-contract.md).

The prior separate parity/shadow workflow is retired. The six validation
lanes now run as jobs in the authoritative `.github/workflows/ci.yml`, so a
single required aggregate waits for actual job results rather than correlating
separate workflows or trusting planner output.

`docs/ci/required-step-manifest.json` inventories the pre-existing validation
steps plus BBA/BIF/BPR additions made on `main`.
`scripts/bci_parallel.py --check` verifies the six-job inventory, every
manifest entry, no conditional skipping, the exact `needs` set, `always()`,
the strict gate command, non-blocking nightly-only Lighthouse, and that the
retired legacy Dev CD job is not reintroduced. Unit tests mutate those
contracts to prove omissions and weakened gates are rejected. The manifest
also pins the complete `ci.yml` content digest; altering a command or its
dependencies requires an explicit manifest update and review.

Fixture dependencies remain in their consumers. The scheduler snapshot and
WooCommerce runtime fixtures stay in `store_runtime`, including the
BIF-to-WooCommerce review roundtrip; browser admin generates the
operational/catalog/review/profitability/alert/commercial-center files in its
own runner before its consumer. Catalog captures its own empty homepage
baseline before the empty→populated/footer assertions; commerce recreates the
published shipping-policy page for product-detail checks and a featured cart
product/coupon for cart checks. Checkout and account fixtures share only their
own `browser_commerce` store. Backup and restore use a separate job and
disposable source/target projects.

Commerce explicitly disables WooCommerce Coming Soon in its own disposable
store before public-page assertions; a contract test rejects removal or
inversion of that setup.

Each WordPress job generates synthetic credentials and a unique Compose
project, starts DB/WordPress with health-based readiness, and tears down its
own volumes. No fixed sleep or cross-job `/tmp` contract is used. On hosted
Ubuntu a disabled local Docker daemon can prevent local startup tests; CI's
Full run remains the authoritative Docker integration test.

`checks` is the stable required context. It accepts only the exact six jobs
with result `success`; absent, additional, failed, cancelled and skipped
results are rejected. Existing protected branch rules are not modified. The
GitHub branch-protection API was read-only verified on 2026-12-05: strict
checks are enabled and the required context is `checks`. The
historical `deploy_dev` job was retired on `main` because its legacy node serves
public store traffic; this validation workflow does not recreate CD or request
OIDC permissions.

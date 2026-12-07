# P0 operational observability (initial release)

The portal remains read-only. Only the authenticated data Lambda may read the fixed versioned S3 object `observability/p0/current.json` in its existing private package bucket. It cannot invoke SSM, run GitHub Actions, read arbitrary S3 keys, or obtain GitHub credentials. The public shell receives no new IAM permission.

## Evidence and interpretation

- Production only: use the existing SSM managed node and fixed host identity. A nonblocking shared deployment lock prevents concurrent observation during a locked deployment. Check container health, tracked Git modifications, plugin/theme mount paths, and the persistent production release marker. Report a mounted checkout SHA only when those identity checks pass. This is not a guarantee of the complete deployed artifact, image or untracked content.
- Storefront: fixed HTTPS GET on the production home page. WooCommerce: fixed public Store API products GET (one item, bounded response, no product details persisted). A blocked or unavailable probe is not proof of end-to-end commerce health. No checkout, order, payment or cart mutation.
- CI: most recent observed main-branch runs for the existing Foundation, portal and preflight workflow IDs. Include their actual head SHA and run ID, not an assertion that the current repository head is deployed. No raw logs or credentials.
- Missing data is unknown; evidence older than five minutes is stale and not shown as current. QA remains inventory-only. The portal refresh reads the most recent published evidence, not a live GitHub query.

## Operator activation

After exact-SHA CI and review, deploy the matching portal package and CloudFormation template through the existing release process. Preserve the custom domain certificate parameter. Review the exact-key S3 read grant; do not broaden it. Use the authenticated operator's existing AWS profile and GitHub CLI from the verified checkout:

```powershell
py -3 infra/ops-control/collect_p0.py --profile bakata
py -3 infra/ops-control/collect_p0.py --profile bakata --publish
```

The first command observes without publishing; the second collects a new snapshot and publishes it with S3 checksum, encryption and conditional write. Run a single collector at a time. No manual JSON download/upload, new token, or QA deployment is required. An unattended single-writer collector (with bounded credentials, schedule, freshness/error monitoring and budget) is a follow-up; this initial PR does not install one. No claim of continuous monitoring until it is activated and observed.

## Acceptance

Verify unknown/stale and fresh snapshots, actual production HTTPS and Woo Store API responses, mounted checkout identity, main workflow links, and authentication/logout. Do not treat the checkout SHA as complete runtime attestation. Keep deployment actions disabled.

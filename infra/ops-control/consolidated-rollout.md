# Consolidated Control v2 activation (P0–P2)

The portal release consists of all three increments. The browser refreshes the authenticated view every 60 seconds while visible and reevaluates evidence age. It does not call the collectors or authenticate to GitHub, SSM or billing directly.

## Release and initial population

1. Require exact-head Foundation, portal and preflight CI on main, then merge via the protected PR.
2. Require the same green post-merge CI and versioned artifact. Use the existing publisher and reviewed CloudFormation change set; preserve CustomDomainCertificateArn and the original endpoint. Review that the only new data role permissions are three exact evidence object reads.
3. From a verified checkout with existing AWS and GitHub CLI sessions, run:

```powershell
py -3 infra/ops-control/collect_all.py --profile bakata --group all --costs --publish
```

The wrapper invokes each existing collector independently, reports its version or a blocked/reconciliation state, and does not print raw output, retry uncertain writes, handle tokens, or require manual JSON uploads. A partial run must be investigated before repeating a write. A complete publication is not a guarantee that all sources were available; the portal distinguishes unknown values.

## Recurrent collection design (not installed)

The wrapper supports two independent groups: fast (P0/P2) and slow (P1). Do not run overlapping instances. Fast sources expire after five minutes; P1 expires after one hour. Cost Explorer is explicitly opt-in, and an automated billing collector should be low-frequency (e.g. daily); before separating its cadence, preserve a verified dated cost snapshot instead of overwriting it with null on non-cost runs.

A permanent cloud scheduler needs a dedicated short-lived identity and a fixed parameter-free host observation mechanism; do not attach SSM or GitHub credentials to the public portal or reuse the deployment identity. The operator profile may expire and is not a durable unattended authentication mechanism. The existing GitHub OIDC provider can support a separate narrowly scoped collector identity, but granting SSM GetCommandInvocation account-wide may expose unrelated output: avoid that by using a reviewed fixed observation producer and restricted evidence-only channel. Existing BCI security inventory must be updated and validated for any new OIDC job. Do not enable a schedule until those controls and the chosen cadence/cost are reviewed.

The existing versioned package bucket currently has no lifecycle configuration. Plan an explicit evidence-only noncurrent-version retention policy (prefix observability/), preserve release artifact versions and current evidence, and review with storage owner before applying; do not expire existing release objects. No schedule, retention policy, role or SSM document is provisioned by this release.

## Live acceptance

Authenticate with MFA, verify the three panels against real source data, automatic refresh, stale/unknown states and logout. Verify no public data access and no execution controls. P2 remains QA-only observation, and BIF commercial counts remain unknown until a verified source is connected.

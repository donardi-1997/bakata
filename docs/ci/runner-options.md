# BCI-11 — Runner options decision

**Decision (2026-12-05): keep GitHub-hosted `ubuntu-24.04`; do not provision
AWS.** This is a measured-infrastructure hold, not a claim that AWS is
slower/always more expensive. We do not have a comparable CodeBuild/EC2 sample,
repository billing/allowance data, or authorization to provision runner
infrastructure. Existing QA and production Lightsail are not CI runner
candidates.

## Comparison

| Option | Cost model available now | Speed/queue | Security and operations | Decision |
|---|---|---|---|---|
| GitHub-hosted standard Linux x64 (current) | GitHub's official rate is **$0.006/min**; each job and partial minute rounds up. Actual charge depends on account allowance, plan and billing records. | No runner fleet to warm or scale; queue still depends on plan concurrency. `ci.yml` runs six lanes in parallel. | Fresh managed GitHub runner per job; smallest operational surface. Caches remain scoped and contain no secrets or test state. | Keep as baseline and collect exact per-job timing. |
| Ephemeral EC2 self-hosted | EC2 hourly instance + boot/idle time, EBS, image/snapshot, network/public IPv4, logs and scale-controller/API costs. No repository-specific estimate yet. | Could benefit from warm capacity and local Docker layers, but cold provisioning, registration and queueing may erase savings. Not measured. | Requires isolated VPC/account, one-job ephemeral lifecycle, least-privilege runner registration, strict egress, external logs and explicit untrusted-PR boundary. GitHub recommends ephemeral autoscaling and warns about persistent runner risk. | No-go without threat model, cost model, approval and equivalent benchmark. |
| AWS CodeBuild on-demand | Official pricing example: `general1.small` is **$0.005/build-minute** (2 vCPU/3 GB in the example), rounded to a whole minute; AWS free-tier/build-plan and ancillary logs/artifacts/KMS/network may change cost. | Managed compute avoids maintaining a fleet; actual GitHub-runner handoff and queue latency have not been measured here. | AWS service-managed compute, but needs GitHub integration, narrowly scoped role/trust, logs and quota/region review. | Candidate for a sandbox comparison only after authorization; not selected from list price alone. |
| Prebuilt runner/CI image | GitHub custom runner images are available only with larger runners; runner price remains and image storage is billed separately. A self-hosted image adds registry/storage and lifecycle costs. | Can reduce repeat setup/downloads; current BuildKit and exact npm/Chromium caches already target that work. No evidence yet that image provisioning dominates. | Image provenance, patch cadence, immutable digest, clean per-job state and cache trust must be maintained. | Defer until measured cache misses show a persistent setup bottleneck. |

The CodeBuild `general1.small` rate is only a published example, not a
like-for-like quote for this Docker/WooCommerce workload: its memory is lower
than a typical GitHub-hosted standard runner, and this repository has no
cost/queue data for either service. EC2 prices vary by region, OS, instance,
commitment and billing components; use the AWS Pricing Calculator for any
future authorized proposal.

## Evidence and follow-up gate

The current GitHub-hosted baseline includes one successful controlled run
(`47556839494`): the parallel Full CI phase completed in 225 s with 735
runner-seconds and zero observed queue time. A same-SHA serial replay was
757 s elapsed / 738 runner-seconds. This is a single sample, with shared-cache
warmup possible; neither runner-seconds nor rounded job minutes are billing
records. It establishes a reproducible GitHub-hosted point of comparison, not
an EC2/CodeBuild performance or cost comparison.

Official documentation consulted 2026-12-05:

- [GitHub Actions runner pricing](https://docs.github.com/en/billing/reference/actions-runner-pricing)
- [GitHub-hosted runners](https://docs.github.com/en/actions/concepts/runners/github-hosted-runners)
- [GitHub self-hosted runners and ephemeral autoscaling](https://docs.github.com/en/actions/reference/runners/self-hosted-runners)
- [GitHub custom-image billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions#custom-image-storage)
- [AWS CodeBuild pricing](https://aws.amazon.com/codebuild/pricing/)
- [AWS Pricing Calculator](https://calculator.aws/)

After successful Full CI, compare baseline and final workflow run using
`scripts/bci_collect_metrics.py` + `scripts/bci_metrics.py`: elapsed/queue,
per-job p50/p95 where sample size supports it, raw runner minutes, rounded
per-job minute estimate, outcomes, retry-derived flakiness and cache markers.
The runner alternatives remain pending until the organization supplies actual
billed usage and authorizes a sandbox experiment. Never connect CI runners to
QA or production Lightsail data/roles.

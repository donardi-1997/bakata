# Shared runtime registry (QA and production)

## Provisioned foundation

Account 765761474007, us-east-1; stack `bakata-runtime-registry`. The 13 repositories are private, immutable, AES256 encrypted and scan-on-push enabled. CloudFormation retains repositories on replacement/deletion and the stack has termination protection. Existing research repositories are unchanged. No lifecycle expiry is configured: add retention only after release/rollback reachability is tracked.

## Separate access stack (NOT deployed)

`runtime-access.json` creates one publisher role, one read-only verifier role and two unattached read-only runtime policies. Before deployment, independently verify that GitHub Environments `ecr-release` and `ecr-verify` exist, have required independent reviewers, prevent self-review and restrict deployment to a reviewed protected release ref. GitHub's environment-form OIDC subject does not include the branch; environment deployment restrictions are essential. If protection is unavailable, do not deploy these roles. Do not trust PR refs or expose private ECR credentials to unreviewed PR code. Existing research OIDC role is untouched. Attach QA/prod policies only to separately approved runtime identities; determine actual host/ECS pull mechanism first, no long-lived credentials. The template deliberately grants neither deployment nor deletion nor signing privileges.

## Promotion contract for #246

1. Review a protected release commit containing the candidate recipes and validators. Run candidate tests and seal all 13 exact archives; baseline failures do not confer permission to deploy and must remain failed until replaced. Use an independently reviewed bootstrap publication path, not a merge bypass.
2. Protected publisher workflow verifies source SHA, workflow identity, run and attempt, exact target set, bundle hashes/layers/config and reports. Publish only exact tested bytes, with unique immutable release tags. Record registry manifest digest and verify pull/config identity for each target; no rebuild in QA or production.
3. Bind signed provenance and SBOM to each digest; design separately scoped signing permissions and verify signatures. Strict Trivy rescan via trusted read-only verifier; reject missing evidence or HIGH/CRITICAL findings. ECR scan-on-push does not substitute for Trivy.
4. Adapt promotion ledger and security inventory to understand verified registry digests and actual runtime pins, including Compose, scripts, task definitions and derived images. Maintain fail-closed required checks. Ensure trusted CI can verify private images without disclosing credentials or image contents to unreviewed PRs.
5. Approve the exact per-environment release manifest and separately authorize backup/cutover. QA and prod reference identical digests; configuration, secrets, volumes, credentials and rollout approvals stay separate. Current production-first strategy can leave QA deployment inactive until launch. Preserve previous manifests and rollback images.
6. Re-run tests on migrated Compose and all consumers; never treat publication as deployment authorization.

## Scope

Registry only is provisioned. No image publication, access stack deployment, signing, pin replacement, merge, deployment, or live data migration. Pipeline and promotion changes are subsequent work coordinated with #246.

## Read-only access audit

Before applying the separate IAM template, run from a reviewed checkout with an authenticated GitHub CLI:

    python scripts/ecr_access_audit.py --reviewed-sha <exact-reviewed-release-sha> --subject-repository <observed-repo-segment>

The audit checks exact repository IDs, release branch HEAD and classic protection, both environments, independent review requirements, administrator bypass, exact branch-only rules and default OIDC configuration. It fails closed on missing/unsupported fields or API access. It does not configure GitHub, prove reviewer independence or obtain a JWT. Verify the actual OIDC subject via a reviewed no-AWS-credentials probe (emit only expected subject, never token). The IAM template has no default SubjectRepository value and accepts only the exact immutable or legacy repository segment for this repository; no wildcard or global OIDC customization. Do not deploy it until settings and the live subject have been verified. See https://docs.github.com/en/actions/reference/security/oidc and https://docs.github.com/en/rest/deployments/environments.

## Bootstrap without bypassing the main security gate

GitHub manual dispatch requires the workflow file on the default branch. Land the independently green #274 foundation on main only after review, so the manual publisher is discoverable. Do not merge #246 or the combined integration into main with a red required security check. Create and protect the exact `release/ecr-bootstrap` ref, review the integrated source and arrange a reviewed update on that branch. The read-only `ecr-bootstrap-build.yml` runs on a push to that exact protected branch and invokes the same reusable strict security workflow; no OIDC or publication permission. Candidate preflight accepts either this exact push workflow with its exact reusable-job prefix or the original standalone manual security dispatch. All other paths/events/refs, missing candidates and unexpected failures remain rejected. Baseline scans and the aggregate security gate retain their genuine failed status until remediated. Verify live protections and OIDC subject before deploying IAM. Do not treat the integration branch itself as a trusted release. See https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows.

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

## Solo-operator contract (owner approved 2026-12-11; staged implementation)

The owner CLI audit on 2026-12-11 returned `protected=false` for the bootstrap ref,
404 for both environments, and default immutable OIDC prefix
`repo:donardi-1997@306037785/bakata@1472601840`. Configuration is not a live
token observation. No IAM role, environment, branch protection or publication
was changed. The independent-review contract above remains binding.

The owner approved a separate **local, short-lived AWS role session** model for
unsigned candidate publication, without deployment authority. The independent-review
GitHub route stays unchanged. This approval is governance only; no specific role
principal, source build, artifact set or upload has been approved.
Do not simulate GitHub environment variables to run the current publisher
locally, disable self-review protection, use an administrator identity to publish,
or introduce a broad OIDC trust policy. No long-lived access keys.

Required controls for each publication:

1. Use the exact reviewed source SHA and an authenticated, complete GitHub
   run/attempt record, full job inventory, immutable artifact IDs/digests, the
   thirteen sealed archives and complete consolidated index. Distinguish
   a PR build from a trusted release build; never reinterpret PR evidence
   as a protected release. Define the reviewed local source/build process
   explicitly if the protected bootstrap route cannot be used.
2. Bind the operator approval to the source SHA, run, attempt, index SHA-256,
   account, region, exact targets and expiration. Record a separate immutable
   authorization receipt. A preflight receipt is non-authorizing.
3. Use an explicitly approved dedicated temporary publisher role scoped to the
   thirteen repository ARNs, with no deployment, policy modification, delete,
   signing or runtime attachment privileges. Establish the exact trusted
   human federation principal through a separate IAM review; never assume
   the current CLI profile is such a principal. No GitHub OIDC trust for
   this proposed local role.
4. Verify the role/session identity, archive and image config identities,
   strictly rescan before any upload, preserve immutable tags and verify
   pulled digest/config and strict remote scan. Partial publication stays
   non-deployable; record per-target outcomes and do not overwrite.
5. Keep signature and provenance verification, operational pin migration,
   Full CI and environment deployment approval separate. A first unsigned
   candidate is not an approved release. Never weaken the HIGH/CRITICAL gate.

If independent reviewers are actually available, retain the existing
protected GitHub route instead. The single-operator contract removes organizational independence for this
separate local route only. It is not a workaround for the protected GitHub
route. IAM deployment and actual uploads require their own reviewed inputs.

### Bootstrap preflight matrix identity correction

The preflight now compares the exact observed generated matrix labels,
including GitHub's 100-character local label truncation, rather than a regex
requiring a final parenthesis or arbitrary recipe/context suffix. Full
baseline image digest identity remains checked against `image.txt`, Trivy
report and SBOM. Tests cover reusable caller prefixes and incorrect matrix
labels. No change to allowed source refs/events, baseline gate failures,
publication authorization, IAM or deployment.

## Solo publication stage 1: exact source and least-privilege template

- `ecr-solo-candidate-build.yml` is a credential-free push workflow on the distinct `release/ecr-solo-candidate` ref. It never grants AWS credentials, uses the same strict security workflow and keeps legacy findings red. The owner must review the exact source and intentionally update the build ref; a PR run is not accepted. No protected bootstrap ref changes.
- `scripts/ecr_solo_preflight.py` reads authenticated GitHub metadata, requires the current reviewed build-ref SHA and newest run/attempt, checks all expanded jobs, downloads exactly 13 bundle ZIPs + six baseline ZIPs + the final index by artifact ID and verifies GitHub ZIP digests, flat safe members, archive checksums, report/SBOM/config identity and the full promotion ledger. It repeats the metadata checks before writing a non-authorizing receipt. Run in a clean reviewed checkout; output outside the checkout; plan for multiple GB of temporary storage. This is read-only with respect to GitHub and AWS.
- `infra/ecr/solo-publisher-access.json` is a separate unprovisioned IAM template: exact reviewed same-account human federation role principal, no default, max one-hour session, only 13 ECR repository ARNs, no OIDC trust, no runtime attachment or deployment, explicit deny of unrelated operations/outside repositories/region. ECR login requires the AWS wildcard resource. The source principal must be independently identified; do not trust the current CLI profile blindly. IAM does not itself enforce local approval files or restrict arbitrary new tags; immutable repositories and the reviewed publisher must enforce the candidate contract.
- Stage 2 below implements the local executor; its operational use is not yet authorized or validated. No signature or deployment authority from the unsigned receipt. Do not run the existing GitHub publisher with simulated environment variables.

The existing access audit, environment reviewers, OIDC trust and protected bootstrap workflow remain unchanged. Stage 1 requires local tests and reviewed source before build or IAM changes.


## Solo publication stage 2: local approval and executor (implementation, not enabled)

`scripts/ecr_solo_publish.py` implements interactive approval and publication on a trusted isolated Linux/WSL workstation. Never run it on production, QA or a shared Docker daemon. Requires a clean checkout of the reviewed solo-build SHA, authentic GitHub metadata, the exact 20 downloaded ZIPs and a separately verified human federation role. The approval binds the source, run/attempt, preflight and index hashes, artifact inventory hash, exact 13 targets, account/region, role and operator STS session; TTL is one hour. Both approval and execution re-extract and reverify the ZIPs. Approval requires typing the exact preflight hash and publication requires typing the exact approval hash. Local receipts are hash-bound audit records, not signed records or IAM constraints; a privileged workstation operator can bypass local code. Do not rely on this as a second reviewer.

Before assuming the dedicated role, the executor verifies the pinned Linux scanner archive and freshly rescans all thirteen sealed images locally. It checks exact temporary session identity, repository immutability/encryption/scan-on-push, publishes by unique candidate tag and verifies registry manifest/config identity, pull and strict remote scan. Uses a temporary isolated Docker credential configuration; never logs keys or passwords. ECR login tokens can outlive STS sessions; local expiry checks and cleanup are not server-side token revocation. Partial pushes may remain in immutable repositories; a new approval is required for retry and matching existing tags are verified, never overwritten. No automatic delete, signing, runtime attachment or deployment. The local Docker daemon and workstation must be trusted and exclusive during execution.

No real publication invocation is authorized by the implementation or its tests. Before use: verify principal and provision reviewed IAM separately, verify ECR repository settings and the actual solo build workflow end-to-end, audit toolchain and run Linux integration rehearsals with mock services, obtain explicit approval of the exact artifact set. The existing OIDC route is unchanged.


### Identity Center principal audit (read-only, 2026-12-11)

The operator supplied a federated STS identity; IAM GetRole independently confirmed the reserved SSO role path and matching immutable RoleId. All thirteen runtime repositories were observed immutable, AES256 encrypted and scan-on-push enabled; the solo publisher role did not exist. The connected AWS identity is different from the operator and must not be trusted or used to publish. No AWS mutation occurred.

The solo IAM template now requires both the exact reserved Identity Center IAM role ARN and the exact observed STS UserId (role ID plus session name), with no defaults or wildcard trust. This narrows trust to the reviewed source session identity instead of every session of the administrative SSO role. It does not prove unique human identity or protect against an administrator who can change IAM; verify IdP assignment and session-name provenance separately. If Identity Center recreates the role or the user session name changes, review the new identity instead of broadening trust. The publisher CLI validates reserved SSO role ARN syntax. The live IAM trust is the authoritative enforcement of the approved UserId. No IAM stack provisioned. See AWS IAM policy variables and global condition keys: https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_variables.html

The read-only Identity Center assignment audit confirmed one direct user and no groups for the current permission set, matching the operator session name. CloudFormation ValidateTemplate accepted the two-parameter template (syntax validation only, not deployment or effective permission proof). All thirteen registries were empty. To preserve partial publication evidence the executor records a non-authorizing push intent before upload and observed registry digest before the remote rescan; absence of a final per-target receipt means the target is not verified. A push interrupted after intent may or may not have created an image. The mocked orchestration test covers successful thirteen-target execution and an initial remote-scan failure with partial evidence; no real AWS/Docker calls. Actual Linux/WSL and effective IAM tests remain necessary.

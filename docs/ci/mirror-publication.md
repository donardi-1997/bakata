# CI mirror publication preflight

Registry stack bakata-ci-mirror-registry CREATE_COMPLETE; five private
immutable repositories verified on 2026-12-11. Publication remains separate.

Use trusted local Linux/WSL with reviewed Skopeo and no runtime host. This
increment only plans: raw source manifest/index SHA-256, unique linux/amd64
child, exact raw config SHA-256 and platform, ordered layer descriptors,
and deterministic destination digest/tag. It does not copy layers, establish
signature/provenance, or validate SBOMs. A mutable BuildKit tag is discovery
only; review its observed digest before passing it to the planner. Keep the
plan outside Git.

    skopeo inspect --raw docker://docker.io/moby/buildkit:buildx-stable-1 | sha256sum
    python3 scripts/ecr_ci_mirror_plan.py --buildkit-digest sha256:<reviewed-digest> --out "$HOME/ci-mirror-plan.json"

The proposed IAM template ci-mirror-publisher-access.json is separate from
registry provisioning and the existing solo runtime publisher. It requires
the exact reviewed same-account human SSO role and userid; no default. Five
exact repository ARNs, temporary role, no OIDC, no deletion or deployment.
Do not execute without specific approval and review of principal/policy.

Next: review plan, strict scoped scan/SBOM evidence, explicitly authorize
publication using a dedicated short-lived role; Skopeo copy with
--preserve-digests from exact platform digest, verify manifest and independently
pull/inspect bytes at destination. Preserve source index binding separately;
a platform digest differs from the index digest. No signature removal or
silent conversion. Do not change CI consumers until receipts exist and
separate read-only access is reviewed. No PR credentials or runtime promotions.

## Public observation in GitHub Actions

The dedicated PR workflow uses anonymous TLS Skopeo inspection only, no AWS
credentials, no deployment permissions, and no image publication. It records
the observed BuildKit tag digest, then verifies all six source manifest and
config blobs against exact digests. The artifact binds the exact checkout SHA;
its status is observed-not-approved. A reviewed local plan and separate
publication authorization are still required. Any network or integrity error
fails the job; an absent receipt is not a success.

# ECR promotion preflight (offline draft)

This is a proposal only, based on the PR #246 checkpoint 26a2ecd. The implementer is independently changing the required checks gate. Do not overwrite or merge either branch automatically.

## Repository and role proposal

One private immutable ECR repository per candidate, under bakata-release/, in us-east-1. The draft generator needs an explicitly verified 12-digit account and exact observed GitHub OIDC subject; it emits JSON to stdout and never invokes AWS, changes resources, or publishes. Select only one observed subject format (legacy or immutable owner/repository IDs), never grant both by default. The environment name supply-chain-publish is proposed, not configured. The exact subject must be confirmed against a trusted token without logging the JWT. The verifier policy is separate, read-only; its trust must be designed for the actual approved consumer. The publisher draft has no signing, deletion, IAM, deployment, repository creation or unrelated permissions. GetAuthorizationToken requires Resource "*"; all other permissions are restricted to the exact 13 repository ARNs and the proposed region. Effective privilege still depends on other attached policies, resource policies and organization controls.

Run locally: python -m unittest discover -s scripts -p test_security_ecr_policy_draft.py

Render with python scripts/security_ecr_policy_draft.py --account ACCOUNT_ID --verified-subject EXACT_OBSERVED_SUBJECT (replace both placeholders after verification). Do not apply the output directly; the top-level document is not an IAM policy. Compare the target set against security_candidate_bundle.ALL_TARGETS at integration.

## Resolve the bootstrap dependency without weakening main

The existing operational pins fail strict scans. Once checks depends on security, merging them to main to establish release provenance would be circular. Do not bypass main, mark failed scans green, temporarily relax branch protection or use PR artifacts as trusted release evidence. Propose a separately protected release ref and independently reviewed candidate-only build/promotion workflow, with a distinct check explicitly limited to the 13 candidate images and bound integration/restore evidence. The existing full operational security gate remains blocking on main and on migration PRs. The release ref must be reviewed, restricted against unreviewed workflow changes and selected by the protected GitHub Environment, whose independent approval and bypass settings must be verified for this private repository's plan. If those controls cannot be enforced, stop and seek a different trusted publication design.

Before authorizing any publisher, audit actual workflow identity, exact environment subject, IAM simulation, consumer registry authentication, signing profile and provenance verification, repository policies and rollback retention. A separate approval is required for signing, publication, migration and deployment. Never create a registry digest from a local image ID.

Official references: https://docs.aws.amazon.com/AmazonECR/latest/userguide/image-push-iam.html and https://docs.github.com/en/actions/reference/security/oidc.

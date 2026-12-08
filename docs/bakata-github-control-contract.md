# BGC-01 — GitHub administrative control contract (proposed)

Status: design only; no credentials, live writes, infrastructure, or permission grants.
Owner: Bakatá. Initial repository: donardi-1997/bakata (repository ID 1472601840,
owner ID 306037785). Region: us-east-1. Initial use case: #282/#288 ECR release
bootstrap; this contract does not authorize that bootstrap or alter its gates.

## Boundary and integration

Bakatá Control remains read-only as defined in docs/bakata-control-portal.md and
infra/ops-control/p1-operations.md. Do not attach a GitHub credential, administrative
role, or arbitrary execution capability to the existing portal or collector Lambdas.
Use a separate GitHub administration worker, dedicated execution identity,
dedicated secret and audit storage, and a separately authenticated owner approval
surface. The existing portal may display sanitized status and link to approvals.
Do not reuse the reader group's permission as write authorization.

A private GitHub App installed on the selected repository only is the proposed
credential. Installation tokens expire after one hour; request only the repository
ID and permissions needed for the operation. Initial App permissions: Metadata
read (implicit), Administration write; do not request Contents write, Actions
write, Secrets, Workflows, Deployments write, organization permissions or account
permissions. Administration write itself is broad at GitHub: the worker's
allowlist is defense in depth, not an upstream permission boundary. Review App
permissions, installation ID and repository selection before activation. The
owner registers/installs the App and places its private key directly in the
dedicated secret through an authorized channel; never paste it into chat, a PR,
a workflow log, a shell history or a browser form operated by the agent.
Do not expose secret values or installation tokens to the portal or ChatGPT.

Read-only plan requests use an installation token reduced to Administration read
and Metadata read. Write tokens are minted only after an authenticated approval
is verified, are never returned, and are revoked when practical after completion.
Only the worker can read its dedicated Secrets Manager secret and decrypt it;
no caller-controlled secret ARN, repository, HTTP URL, token scope or shell.
Disable webhook delivery initially; no public administrative invocation endpoint.
Use AWS IAM-signed invocation with a dedicated, least-privilege caller role if
the connected AWS channel can be verified to support it. The approval service
must have a separate role; the caller must not be able to write approvals,
change the worker code or role, read the secret, or bypass the broker policy.
A broad AWS administrator identity is not a security boundary; validate and
separate actual caller grants before making any claim of isolation.

## Initial operation catalog

All targets are exact, not glob expressions. Read operations return only
normalized configuration, no secrets. Initial write operations are proposals
pending implementation and acceptance:

| Operation | Exact targets | Preconditions |
|---|---|---|
| repository.audit | repository identity, release branch, two environments, branch policies, OIDC subject configuration | read only |
| branch.protection.reconcile | release/ecr-bootstrap | owner-approved exact diff; no existing control weakened |
| environment.policy.reconcile | ecr-release, ecr-verify | owner-approved exact diff; no existing control weakened |
| environment.branch_rule.add | same two environments, branch release/ecr-bootstrap only | exact missing branch rule, no tag/glob; no deletion |
| operation.status | exact request ID | read-only sanitized audit receipt |

No general REST proxy, arbitrary path/method/body, arbitrary CLI, arbitrary
workflow dispatch, role assumption on behalf of the caller, secret/variable
write, OIDC customization, force push, protection deletion, rule bypass,
repo deletion, app installation modification, approval submission, signing,
publication, deployment, or production mutation. Additional operation types
require an explicit reviewed contract and separate permission assessment.
The worker cannot approve or merge a PR. Main protection is audit-only.

## Plan / approve / apply / verify

1. Authenticate caller; bind request to repository/owner/installation identity,
   operation, exact resource and reviewed contract version. Validate against a
   closed schema; deny unknown or duplicate fields. Normalize GET results and
   verify all pages; 404, 403, unsupported plan feature and incomplete responses
   are distinct and fail closed rather than treated as empty settings.
2. Build a canonical plan with request ID, requester, expected current state
   digest, exact desired diff, reviewed release SHA when applicable, expiry,
   policy version, and compensation instructions. Store immutable plan and
   its SHA-256. No live write during planning.
3. Obtain explicit owner approval through an independently authenticated
   surface, using the existing Cognito identity only after validating claims,
   a separate admin approval group and fresh MFA/reauthentication. Never infer
   MFA freshness from an ordinary access token. The approval binds plan hash,
   principal, operation, resource, expiry and one-time nonce. The executor
   cannot create its own approval. The initial model supports a single human
   owner, not fictional independent staff. This does not itself change the
   current ECR independent-review contract or waive its protected-ref gate.
4. On apply, acquire a per-repository conditional lock and atomically consume
   the approval (DynamoDB conditional/transactional state transitions proposed).
   Check expiry (15 minutes maximum proposed), caller, nonce, plan and policy
   hashes, current resource digest and exact release SHA again. Reject drift
   and require a new plan. No caller-supplied approval boolean. No generic
   write retries after ambiguous network errors. Reconcile exact remote state
   before retrying. Use HTTPS api.github.com only; prohibit redirects to other
   origins. Respect rate limits, fixed timeouts and bounded responses.
5. Verify with a fresh read; compare complete normalized state to expected
   state, including preserved unrelated controls. Return verified, blocked,
   drifted, partial or unknown; no optimistic success. Record before/after
   digests, plan and approval IDs, GitHub request ID, code SHA, timestamps and
   sanitized error codes. Multi-step changes are not atomic across GitHub;
   on partial failure stop and require a new reviewed plan. Compensation is
   a distinct approved plan, never an automatic rollback that weakens controls.
   Do not claim GitHub provides atomic compare-and-swap for these endpoints:
   concurrent external admin edits remain a residual risk.

## ECR acceptance and policy

Existing infra/ecr/README.md and scripts/ecr_access_audit.py are authoritative
until explicitly amended. Current independent-review requirements conflict with
a one-human model; do not silently change them. A separate reviewed ECR policy
decision must define how the owner approves a reviewed immutable release SHA
and how that approval is enforced before assuming the publisher role.
If required GitHub protections or environment features are unavailable under
the repository plan, stop; no workaround that weakens trust or uses a personal
PAT. Verify actual feature support before choosing an approval mechanism.

For initial live acceptance: audit branch and environment settings, compare
to reviewed policy, show exact plan, obtain owner authorization, apply only
allowed changes and verify. Separately observe the actual OIDC subject without
AWS credentials or exposing JWT; satisfy ecr_access_audit.py (or a separately
approved replacement). No ECR IAM stack, image push or production migration
is authorized by BGC-01.

## Evidence, recovery, and rollout

Use a separate append-only audit writer (no DeleteObject), encrypted private
versioned storage, conditional idempotency ledger and minimal CloudWatch logs;
do not store raw tokens, keys, headers, request bodies with secrets or PII.
Retention and any Object Lock mode require explicit budget/retention review.
Log denied as well as successful operations. Alert on drift, unexpected
permission, partial apply, expired approval, and audit failure. If durable audit
or lock storage fails, block new writes. A read-only scheduled drift check
must never automatically restore security settings or trigger publication.
Owner can suspend invocation, disable the App installation or revoke its key
through an independent recovery channel; test this before write activation.

BGC-02: owner creates private App and verifies minimal permissions, selected
repo, feature support and secret bootstrap; no administrative write.
BGC-03: separate AWS stack with scoped worker, approval and invocation roles,
secret reference, ledger and audit resources; validate change set and budget.
BGC-04: typed planner, read-only adapter, fake API tests and negative tests
(unknown targets, malformed or stale approvals, replay, drift, partial errors,
rate limits, denied permission, unexpected fields, token redaction).
BGC-05: actual connected invocation and owner-approval identity acceptance;
demonstrate caller cannot mint approval or read secret; rehearse kill switch.
BGC-06: approved ECR-specific operation and post-change evidence, then separate
ECR release progression. Do not activate writes before all preceding gates.

Official API references (verify against actual repository and plan):
- https://docs.github.com/en/rest/branches/branch-protection
- https://docs.github.com/en/rest/deployments/environments
- https://docs.github.com/en/rest/deployments/branch-policies
- https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app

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

## Frozen observation and staged publication candidate

Observation run 48873625163 attempt 1, artifact 16569111455, exact source
672d0732a95f9cf5da101f4c155aacaf11f9f923. The source lock contains the
six observed platform manifests and all 70 ordered layer descriptors.
Compressed layer total 788582578 bytes (788.58 MB / 752.05 MiB), before dedup.
Both AWS stacks are CREATE_COMPLETE; only the dedicated human publisher role
has been created, not a CI reader.

Use reviewed local Linux/WSL, trusted Skopeo/AWS CLI and independently
verified Trivy executable and SHA-256. The prepare phase makes no AWS calls.
It copies each leaf into a private directory using preserve-digests, checks
the manifest and every compressed layer/config hash and size, and scans the
same immutable remote leaf with strict HIGH/CRITICAL rejection and an
identity-bound CycloneDX SBOM. A single failure prevents a complete prepared
receipt. A scan may block existing baseline images; do not waive this gate.
The source observation itself is not a vulnerability scan or signature proof.

    python3 scripts/ecr_ci_mirror_publish.py prepare --work "$HOME/ci-mirror-stage" --trivy /path/to/reviewed/trivy --trivy-sha256 <verified-executable-sha256>

Review all reports and exact prepared.json SHA-256; separate explicit human
publication approval is required. The publish command must only be used
from the same clean reviewed checkout with the same prepared directory:

    python3 scripts/ecr_ci_mirror_publish.py publish --work "$HOME/ci-mirror-stage" --profile bakata --approved-receipt-sha256 <approved-hash> --execute-ci-mirror-publication

The publisher revalidates all blobs and scan evidence before assuming the
dedicated role, uses an isolated temporary registry auth file, refuses an
immutable tag mismatch, and independently re-downloads each destination
digest with full blob verification. Existing exact tags are reverified, not
overwritten. A partial failure may leave immutable images and partial receipts;
no deletion or rollback of registry content. This is a CI mirror, not a
release or a production deployment. Local receipt hashes are not signatures.
No live publication or consumer migration performed by this commit.

## Hosted full-blob diagnostic

A separate PR-only matrix checks the six frozen leaves using the same stage_image
function as the local publisher, with anonymous public source access and the
existing hash-verified Trivy 0.77.0 archive. No AWS/OIDC permissions, no image
uploads and no publication receipt. Each shard is independent so a failing scan
or transport does not cancel the others. Only diagnostic reports are uploaded,
never the image blobs. HIGH/CRITICAL remains a blocking gate. The local operator
must independently prepare and approve the exact publication receipt.

## Remediation gate

Run 48875420831 attempt 1 verified all six staged images' compressed blobs and
rejected all six on HIGH/CRITICAL findings. The exact six report artifact IDs
are recorded in ecr_ci_mirror_remediation.py. The read-only inventory workflow
reuses the existing reports, verifies image identity and source run metadata,
and groups distinct findings by severity/package/installed/fixed version.
A fixed version is a remediation lead, not proof of a clean replacement.
No findings are suppressed and no registry publication is permitted. Select
reviewed replacement pins only after compatibility and clean scans; do not
change the source lock or runtime dependencies blindly.

## Replacement discovery (not a pin update)

Inventory run 48876265766, source run 48875420831 attempt 1: 738 HIGH, 11
CRITICAL findings per image/package/version; 467 have a reported fix, 282
have none. BuildKit, MariaDB and WP CLI have fixes reported for all findings.
Debian-based PHP, Python and WP Apache also have unfixed findings. A new
credential-free PR matrix inspects candidate tags, resolves exact platform
digests, verifies all blobs and scans strictly; it compares selected version
metadata with the previous leaf. PHP/Python bookworm variants are hypotheses,
not approved compatibility changes. A candidate matching the known blocked
leaf is explicitly rejected. No source lock, consumers or deployment changes.
A clean scan is necessary but not sufficient: require full compatibility and
exact SHA Full BCI before promotion. No exception for HIGH/CRITICAL.

## Second remediation wave

Run 48878964233: WP CLI candidate source index 06b0e31e..., AMD64 leaf
94c0df53... preserves PHP 8.3.37 and has zero HIGH/CRITICAL findings.
All other first-wave candidates remain blocked (PHP Bookworm 396, Python
Bookworm 87, WP Apache 330, MariaDB 28, BuildKit unchanged 31). Preserve
that evidence, keep the six-image publication lock unchanged, and reject the
Bookworm hypotheses. Second-wave discovery examines PHP CLI Alpine and Python
Alpine; musl, system tools, extensions and wheel compatibility are unproven.
The separate WP CLI diagnostic substitutes its exact clean leaf only inside
a disposable hosted checkout, then uses existing store bootstrap and fixture
tests. This is not the authoritative Full BCI or authorization to publish.
No CI consumer pins, runtime Dockerfiles, or deployment manifests are changed.

## Compatibility wave

Run 48880661359: exact PHP 8.3.37 Alpine and Python 3.12.16 Alpine leaves
have zero HIGH/CRITICAL findings; evidence recorded in
ci-mirror-alpine-candidates.json. Evaluate PHP lint and representative offline
contracts; run existing Intelligence fixture, scheduler and release probes
using the exact Python leaf in a disposable Dockerfile. Native extensions,
optional wheels and other workloads remain subject to full compatibility.
Run 48880661730 WP CLI failed WooCommerce activation after install, with
missing wp_woocommerce_attribute_taxonomies and unexpected output. Compare
old and new CLI in separate fresh stores, capture versions and table/plugin
state on failure; no suppression, activation workaround or production changes.
Existing publication lock and active dependencies remain unchanged.

## Derived-image diagnostics

Run 48881243802: PHP Alpine lint and ten offline contracts passed. Python
Alpine ran 1238 tests, 25 skipped, one setUpClass error because the openssl
executable was absent in test_research_proxy_auth.AuthTests. Add openssl only
in the disposable Intelligence Dockerfile, scan the exact local fixture ID,
then repeat the complete fixture/scheduler checks. APK package selection is
experimental, not a reproducible approved base build.
Run 48881243599: baseline WP-CLI 2.12.0 passed, candidate WP-CLI 3.0.1 failed
WooCommerce activation. A third disposable variant copies only the exact
old WP-CLI executable from the immutable baseline onto the zero-finding new
Alpine leaf, verifies its hash and version, strictly scans the resulting
local image, then uses the unchanged bootstrap and existing tests. No
activation suppression. Derived images are experiments; they are not upstream
mirror leaves, and require separate reviewed build provenance and publication
policy before any future use. Trivy PASS is not proof of all application-level
vulnerability coverage. No active pins or deployment changes.

## Third upstream remediation wave

Run 48881933859: PHP Alpine selected contracts passed; Python Alpine plus
OpenSSL 3.5.10 passed strict local scan and 1243 registered tests (24 skips),
scheduler and release probes. Run 48881933817: reconstructed WP-CLI 2.12.0
passed strict local scan and selected WooCommerce fixtures; upstream WP-CLI
3.0.1 still failed activation. These are diagnostic results, not release
admission or publication approvals.

Evaluate official BuildKit v0.35.2 (upstream release 2026-12-10), MariaDB
11.4.14-ubi9 (same DB release, alternate OS), and WordPress PHP 8.3 FPM Alpine.
References: https://github.com/moby/buildkit/releases/tag/v0.35.2,
https://github.com/docker-library/official-images/blob/master/library/mariadb,
https://hub.docker.com/_/wordpress . Tags are discovery only. Report exact
immutable leaves and scan/SBOM identity as before, with blocking targets
by binary/package class to direct any later rebuild. FPM is not a replacement
for Apache HTTP: a clean scan yields scan-pass-topology-pending and requires
review of FastCGI proxy, health, routing, persistence, and all CI consumers.
Never substitute FPM for Apache by changing only an image pin. Existing source
lock and publication gate unchanged. No ECR, IAM, PROD or TEST writes.

## Fourth remediation step

Run 48884173854: official BuildKit v0.35.2 is the same blocked leaf;
MariaDB UBI9 has 29 HIGH and 1 CRITICAL (gosu accounts for 25 HIGH and
1 CRITICAL, plus four OS findings without fixes reported). Retain the Ubuntu
baseline for subsequent remediation. FPM Alpine PHP 8.3.37 has one HIGH
finding in dbus-libs, with a fix reported. Patch that package in a disposable
build from the exact observed leaf, record package versions, strictly scan
and check FPM configuration, required PHP extensions and exact WordPress
version. APK repository state is experimental and not reproducible approval.
Even a clean scan and prerequisites PASS do not establish HTTP topology
compatibility or authorize deployment. Extend the original report inventory
with binary target names to plan targeted BuildKit/gosu rebuilds; no removal
of files or suppression of findings. No active pin, ECR or runtime changes.

## Fifth remediation step

Run 48884522368 patched dbus-libs 1.16.4-r1 -> 1.16.6-r0 and passed
strict scan. FPM config/extensions passed, but WordPress 7.2 failed the
required 7.1.5 version check. Discover the exact 7.1.5/PHP 8.3 FPM Alpine
upstream tag instead, freeze its leaf for the diagnostic, reject version drift,
patch the package and rescan. Prior evidence and active pins stay unchanged.

Original target inventory run 48884522196 identifies gosu as the only
vulnerable Go executable in MariaDB, plus libc6/libc-bin. Rebuild gosu 1.19
from upstream commit 6456aaa0f3c854d199d0f037f068eb97515b7513 using Go
1.27.5 (security release 2026-12-08), checksum-verified module/toolchain
resolution, CGO disabled, readonly module build and real VCS metadata.
Verify old and new gosu identity, replace only that binary, upgrade glibc
packages, strictly rescan, and check privilege drop and isolated DB health
and SQL smoke. This is not a reproducible release: APT repositories and
Go toolchain download evidence require a separately reviewed build lock.
BuildKit inventory identifies four CNI binaries, runc, buildkitd and BusyBox;
a coordinated source rebuild is still required. No publication, no PROD/TEST.

## MariaDB source identity correction

Run 48885040325 stopped before compilation: the pinned MariaDB leaf reports
exactly 1.20 (go1.24.6 on linux/amd64; gc), not the assumed gosu 1.19.
Use the independently resolved upstream gosu 1.20 commit
29b939aa5bd4dc588af765b8248f6e39150d2565 (version.go and go.mod checked).
Require both exact old and rebuilt version output and preserve early build
evidence on failure. Do not downgrade or bypass identity checks. Existing
strict scan, privilege-drop and database smoke gates remain unchanged.
Run 48885040093: version-specific WordPress 7.1.5/PHP 8.3.37 FPM diagnostic
passed strict scan, FPM config and required extension checks; HTTP/FastCGI
integration is still pending. No publication or production authorization.

## BuildKit remediation experiment

Run 48885558163: MariaDB gosu 1.20/Go 1.27.5 and libc6/libc-bin
2.39-0ubuntu8.13 passed strict scan and privilege-drop/DB smoke.
BuildKit v0.35.2 commit 44bd8481ac316b532d5514834d7796cfcd1f4ec6 declares
CNI v1.9.1 (adc3e6b5b581638afbd194cf2e9319ecbb0151a1) and runc v1.5.2
(29dd3dc2b13b4123162e5fe132504bb4b15569f1). First inspect original binary
metadata and reject mismatched provenance. Rebuild four CNI binaries from
unchanged vendored source, runc with x/net v0.62.0 and BuildKit daemon with
moby/go-archive v0.3.0. Use Go 1.27.5 and static builds, retain seccomp,
record module diffs, binary hashes, version output and strict local scan.
Patch BusyBox packages; preserve the other files of the exact base leaf.
Host APT and Alpine package state and transitive module changes need review;
not an approved reproducible release. Prerequisites PASS is not proof of
Buildx, CNI, sandbox or cache integration. No source lock, ECR or runtime
change; no authorization to publish or deploy.

### BuildKit module command correction

Run 48886762054, job 150342501718, reached runc module resolution after
original source identity checks and CNI compilation. Go 1.27.5 rejected
`go get -mod=mod` with "flag provided but not defined: -mod". Remove that
unsupported flag from both go get calls; retain explicit module mode on
list/build, check the exact selected module versions, and keep module
verification and diffs. Clear inherited GOFLAGS, record compiler package
versions and avoid needrestart-triggered service restarts in the disposable
runner. Capture ELF program headers before checking INTERP so readelf failure
cannot be mistaken for a static executable. No scanner bypass or pin changes.
New compilation, scan and functional results remain pending.

### BuildKit runc source tag and compiler correction

Run 48887291478 artifact 16573379877: all six binaries compiled and matched
in-image hashes; BusyBox was upgraded to 1.37.0-r32. Exact image ID
sha256:da696a63a32594d439ce0f6247a305a66825920bf05cf6066f847ea14bcb927e
was rejected with five HIGH findings on the runc main module, reported as
v0.0.0-20260924211222-29dd3dc2b13b+dirty (CVE-2016-3697,
CVE-2019-16884, CVE-2021-30465, CVE-2025-31133, CVE-2025-52881).
The commit is the upstream v1.5.2 release, but the shallow checkout lacked
its authentic annotated tag. Fetch and verify tag object
b622a5992f0ba88fda05f2fd037d151b4fc5cc88 and its peeled exact commit;
require real v1.5.2+dirty metadata with VCS modified=true and preserve the
reviewable go.mod/go.sum diff. No synthetic tag, metadata rewrite, ignore,
or vulnerability exception. The old image reports libseccomp 2.6.2 but the
Ubuntu compiler installed 2.5.5. Resolve the Go 1.27.5 Alpine 3.24 builder
by verified AMD64 leaf, install and record build packages inside the ephemeral
builder, require libseccomp 2.6.2 at compilation and in the executable,
use readonly module build with the actual modified checkout. Host packages
are no longer upgraded. Diagnostic source discovery and APK package state
are not release approval or reproducible build locks. Full strict scan and
integration remain mandatory. No active pins, registry or runtime writes.

## BuildKit integration and block closure

Run 48892949374 passed strict scan and prerequisites on exact image ID
sha256:c005ca5f71bd24923389d2ad44dfefb882c54c8a338339d35517b153fe4993da,
with authentic runc v1.5.2+dirty and libseccomp 2.6.2. All six alternatives
have observed zero HIGH/CRITICAL findings in their diagnostic builds; this
is not release admission. Add a hosted, credential-free Buildx smoke after
the same-job scan, revalidate receipt/hash/identity, start two uniquely named
disposable docker-container builders with network none and the exact scanned
image, execute a synthetic nonroot/network-none stage from scratch, export
local cache and require execution-stage cache hit in the second builder.
No external base image in the fixture, no registry output, no default builder
change. Cleanup only owned builders. This does not test the CNI network path,
all Buildx options, or WordPress FPM HTTP topology. No active pin changes.

Iteration policy requested by operator 2026-12-12: targeted diagnostics and
fast checks during the block; do not dispatch authoritative Full BCI until
its final exact SHA is ready to integrate. Full BCI remains mandatory just
before merge, and must be repeated if that SHA changes. Existing automatic
PR checks are not Full BCI and remain enabled. No deployment authorization.

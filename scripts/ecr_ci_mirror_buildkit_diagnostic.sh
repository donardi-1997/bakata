#!/usr/bin/env bash
# Hosted disposable experiment. No registry write or deployment.
set -euo pipefail
umask 077
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted ]]
[[ "$GITHUB_REPOSITORY" == donardi-1997/bakata && "$GITHUB_EVENT_NAME" == pull_request ]]
[[ "$RUNNER_OS" == Linux && "$RUNNER_ARCH" == X64 && "$GITHUB_RUN_ID" =~ ^[0-9]+$ ]]
[[ -z "${AWS_ACCESS_KEY_ID:-}${AWS_SECRET_ACCESS_KEY:-}${AWS_SESSION_TOKEN:-}${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-}" ]]
test "$(git rev-parse HEAD)" = "$MIRROR_HEAD_SHA"
root="$(mktemp -d "$RUNNER_TEMP/buildkit-derived.XXXXXXXX")"
evidence="$RUNNER_TEMP/buildkit-build-evidence"
mkdir "$evidence" "$root/context" "$root/original"
base=moby/buildkit@sha256:8733a13224e377fe2559853a728b8fe73f07aa810a159bfd8120b0e83750c483
docker pull --platform linux/amd64 "$base"
test "$(docker image inspect "$base" --format '{{.Id}}')" = sha256:8f17a666aa5457a275573a11207bd7501790b4d73360029c16a7ea499976236e
cid="$(docker create --network none "$base")"
trap 'docker rm -v "$cid" >/dev/null 2>&1 || true' EXIT
export GOTOOLCHAIN=go1.27.5 GOSUMDB=sum.golang.org GOPROXY=https://proxy.golang.org
export GOPRIVATE= GONOSUMDB= GONOPROXY= GOWORK=off GOENV=off GOOS=linux GOARCH=amd64
export CGO_ENABLED=0 GOFLAGS= LC_ALL=C
go version | tee "$evidence/go-version.txt"
grep -F 'go1.27.5 linux/amd64' "$evidence/go-version.txt"
for binary in buildkit-cni-bridge buildkit-cni-firewall buildkit-cni-host-local buildkit-cni-loopback buildkit-runc buildkitd; do
  docker cp "$cid:/usr/bin/$binary" "$root/original/$binary"
  go version -m "$root/original/$binary" | tee "$evidence/old-$binary.txt"
done
docker run --rm --network none --entrypoint buildkitd "$base" --version | tee "$evidence/old-buildkitd-version.txt"
grep -F 'v0.35.2' "$evidence/old-buildkitd-version.txt"
docker run --rm --network none --entrypoint buildkit-runc "$base" --version | tee "$evidence/old-runc-version.txt"
grep -Fx 'runc version 1.5.2' "$evidence/old-runc-version.txt"
grep -Fx 'libseccomp: 2.6.2' "$evidence/old-runc-version.txt"
for name in bridge firewall host-local loopback; do
  grep -F 'github.com/containernetworking/plugins' "$evidence/old-buildkit-cni-$name.txt"
  grep -Eq 'v1\.9\.1|vcs.revision=adc3e6b5b581638afbd194cf2e9319ecbb0151a1' "$evidence/old-buildkit-cni-$name.txt"
done
grep -F 'github.com/moby/go-archive' "$evidence/old-buildkitd.txt"
grep -F 'v0.2.0' "$evidence/old-buildkitd.txt"
grep -F 'golang.org/x/net' "$evidence/old-buildkit-runc.txt"
grep -F 'v0.55.0' "$evidence/old-buildkit-runc.txt"

checkout() {
  local repo="$1" commit="$2" target="$3"
  git init -q "$target"
  git -C "$target" -c http.sslVerify=true fetch --depth=1 "https://github.com/$repo.git" "$commit"
  git -C "$target" checkout --detach FETCH_HEAD
  test "$(git -C "$target" rev-parse HEAD)" = "$commit"
}
checkout containernetworking/plugins adc3e6b5b581638afbd194cf2e9319ecbb0151a1 "$root/cni"
checkout opencontainers/runc 29dd3dc2b13b4123162e5fe132504bb4b15569f1 "$root/runc"
# Fetch the authentic upstream annotated tag, not a locally fabricated tag.
# GitHub verified this tag object; verify its object ID and peeled commit again.
git -C "$root/runc" -c http.sslVerify=true fetch --depth=1 --no-tags https://github.com/opencontainers/runc.git refs/tags/v1.5.2:refs/tags/v1.5.2
test "$(git -C "$root/runc" rev-parse refs/tags/v1.5.2)" = b622a5992f0ba88fda05f2fd037d151b4fc5cc88
test "$(git -C "$root/runc" cat-file -t refs/tags/v1.5.2)" = tag
test "$(git -C "$root/runc" rev-parse 'refs/tags/v1.5.2^{commit}')" = 29dd3dc2b13b4123162e5fe132504bb4b15569f1
test "$(git -C "$root/runc" describe --tags --exact-match HEAD)" = v1.5.2
git -C "$root/runc" cat-file -p refs/tags/v1.5.2 > "$evidence/runc-upstream-tag.txt"
checkout moby/buildkit 44bd8481ac316b532d5514834d7796cfcd1f4ec6 "$root/buildkit"
# Build CNI from its unchanged vendored source with the updated compiler.
(
  cd "$root/cni"
  for entry in main/bridge meta/firewall ipam/host-local main/loopback; do
    name="${entry##*/}"
    go build -mod=vendor -trimpath -buildvcs=true -o "$root/context/buildkit-cni-$name" "./plugins/$entry"
  done
  test -z "$(git status --porcelain)"
)
# Resolve modules on the host without installing or changing host packages.
(
  cd "$root/runc"
  go get golang.org/x/net@v0.62.0
  test "$(go list -mod=mod -m -f '{{.Version}}' golang.org/x/net)" = v0.62.0
  test "$(go list -mod=mod -m -f '{{.Version}}' golang.org/x/sys)" = v0.49.0
  go mod download
  go mod verify
  test "$(git status --porcelain)" = "$(printf ' M go.mod\n M go.sum')"
  git diff -- go.mod go.sum > "$evidence/runc-module-diff.patch"
  go list -mod=mod -m all > "$evidence/runc-modules.txt"
)
# Reproduce the upstream musl/static-seccomp build environment instead of
# downgrading libseccomp to the hosted Ubuntu runner's 2.5.5.
# Discovery tag is only used for metadata; pull the verified AMD64 leaf.
skopeo inspect --tls-verify=true --no-creds --raw docker://docker.io/library/golang:1.27.5-alpine3.24 > "$evidence/runc-builder-index.json"
index_digest="sha256:$(sha256sum "$evidence/runc-builder-index.json" | cut -d' ' -f1)"
skopeo inspect --tls-verify=true --no-creds --raw "docker://docker.io/library/golang@$index_digest" > "$root/builder-index-confirmed.json"
cmp "$evidence/runc-builder-index.json" "$root/builder-index-confirmed.json"
leaf="$(python3 - "$evidence/runc-builder-index.json" "$index_digest" <<'PY'
import json, re, sys
data = json.load(open(sys.argv[1]))
assert data["schemaVersion"] == 2
if "manifests" in data:
    matches = [x for x in data["manifests"] if x.get("platform", {}).get("os") == "linux"
               and x.get("platform", {}).get("architecture") == "amd64"
               and not x.get("platform", {}).get("variant")]
    assert len(matches) == 1
    digest = matches[0]["digest"]
else:
    assert "config" in data and "layers" in data
    digest = sys.argv[2]
assert re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
print(digest)
PY
)"
builder="docker.io/library/golang@$leaf"
skopeo inspect --tls-verify=true --no-creds --raw "docker://$builder" > "$evidence/runc-builder-manifest.json"
test "sha256:$(sha256sum "$evidence/runc-builder-manifest.json" | cut -d' ' -f1)" = "$leaf"
config="$(jq -er '.config.digest' "$evidence/runc-builder-manifest.json")"
docker pull --platform linux/amd64 "$builder"
test "$(docker image inspect "$builder" --format '{{.Id}}')" = "$config"
test "$(docker image inspect "$builder" --format '{{.Os}}/{{.Architecture}}')" = linux/amd64
printf '%s\n%s\n%s\n' "$index_digest" "$builder" "$config" > "$evidence/runc-builder-identity.txt"
mkdir "$root/runc-output"
docker run --rm --platform linux/amd64 \
  -v "$root/runc:/src:ro" -v "$root/runc-output:/out" \
  -w /src -e "OUTPUT_UID=$(id -u)" -e "OUTPUT_GID=$(id -g)" \
  -e GOTOOLCHAIN=local -e GOSUMDB=sum.golang.org -e GOPROXY=https://proxy.golang.org \
  -e GOPRIVATE= -e GONOSUMDB= -e GONOPROXY= -e GOWORK=off -e GOENV=off -e GOFLAGS= \
  -e GOOS=linux -e GOARCH=amd64 -e CGO_ENABLED=1 \
  --entrypoint sh "$builder" -eu -c '
    apk add --no-cache gcc musl-dev libseccomp-dev libseccomp-static pkgconf git
    apk info -v > /out/runc-builder-packages.txt
    go version | grep -F "go1.27.5 linux/amd64"
    test "$(pkg-config --modversion libseccomp)" = 2.6.2
    pkg-config --modversion libseccomp > /out/runc-libseccomp-version.txt
    git config --global --add safe.directory /src
    test "$(git rev-parse HEAD)" = 29dd3dc2b13b4123162e5fe132504bb4b15569f1
    test "$(git describe --tags --exact-match HEAD)" = v1.5.2
    go mod download
    go mod verify
    go build -mod=readonly -trimpath -buildvcs=true \
      -ldflags "-extldflags -static -X main.gitCommit=29dd3dc2b13b4123162e5fe132504bb4b15569f1 -X main.extraVersion=bakata-diagnostic" \
      -tags "apparmor seccomp netgo cgo static_build osusergo" -o /out/buildkit-runc .
    chown "$OUTPUT_UID:$OUTPUT_GID" /out/*
  '
install -m 0755 "$root/runc-output/buildkit-runc" "$root/context/buildkit-runc"
cp "$root/runc-output"/runc-*.txt "$evidence/"
# Preserve the honest dirty marker. A missing tag or a clean/older version
# is not acceptable evidence for this modified build.
go version -m "$root/context/buildkit-runc" > "$evidence/new-buildkit-runc.txt"
grep -E '^[[:space:]]*mod[[:space:]]+github.com/opencontainers/runc[[:space:]]+v1\.5\.2\+dirty([[:space:]]|$)' "$evidence/new-buildkit-runc.txt"
grep -F 'vcs.revision=29dd3dc2b13b4123162e5fe132504bb4b15569f1' "$evidence/new-buildkit-runc.txt"
grep -F 'vcs.modified=true' "$evidence/new-buildkit-runc.txt"
grep -E '^[[:space:]]*dep[[:space:]]+golang.org/x/net[[:space:]]+v0\.62\.0([[:space:]]|$)' "$evidence/new-buildkit-runc.txt"
(
  cd "$root/buildkit"
  go get github.com/moby/go-archive@v0.3.0
  test "$(go list -mod=mod -m -f '{{.Version}}' github.com/moby/go-archive)" = v0.3.0
  go mod download
  go mod verify
  git diff -- go.mod go.sum > "$evidence/buildkit-module-diff.patch"
  go list -mod=mod -m all > "$evidence/buildkit-modules.txt"
  go build -mod=mod -trimpath -buildvcs=true \
    -ldflags '-X github.com/moby/buildkit/version.Version=v0.35.2-bakata-diagnostic -X github.com/moby/buildkit/version.Revision=44bd8481ac316b532d5514834d7796cfcd1f4ec6 -X github.com/moby/buildkit/version.Package=github.com/moby/buildkit' \
    -tags 'osusergo netgo static_build seccomp grpcnotrace' -o "$root/context/buildkitd" ./cmd/buildkitd
)
for binary in "$root/context"/buildkit*; do
  file "$binary"
  headers="$evidence/elf-$(basename "$binary").txt"
  readelf -l "$binary" > "$headers"
  if grep -q 'INTERP' "$headers"; then echo "Non-static executable: $binary" >&2; exit 1; fi
  go version -m "$binary" | tee "$evidence/new-$(basename "$binary").txt"
  grep -F 'go1.27.5' "$evidence/new-$(basename "$binary").txt"
done
(cd "$root/context"; sha256sum buildkit* > "$evidence/binaries.sha256")
cat > "$root/context/Dockerfile" <<'DOCKERFILE'
FROM moby/buildkit@sha256:8733a13224e377fe2559853a728b8fe73f07aa810a159bfd8120b0e83750c483
COPY --chown=0:0 --chmod=0755 buildkit* /usr/bin/
RUN apk upgrade --no-cache busybox busybox-binsh ssl_client
DOCKERFILE
tag="bakata-ci-diagnostic-buildkit:$GITHUB_RUN_ID"
docker build --platform linux/amd64 --tag "$tag" "$root/context"
docker run --rm --network none --entrypoint sh "$tag" -c 'cd /usr/bin; sha256sum buildkit-cni-bridge buildkit-cni-firewall buildkit-cni-host-local buildkit-cni-loopback buildkit-runc buildkitd' > "$evidence/image-binaries.sha256"
diff -u "$evidence/binaries.sha256" "$evidence/image-binaries.sha256"
docker run --rm --network none --entrypoint buildkitd "$tag" --version
docker run --rm --network none --entrypoint buildkit-runc "$tag" --version | tee "$evidence/new-runc-version.txt"
grep -Fx 'libseccomp: 2.6.2' "$evidence/new-runc-version.txt"
python3 scripts/ecr_ci_mirror_derived_scan.py --image "$tag" --out "$RUNNER_TEMP/buildkit-derived-scan" --trivy "$(command -v trivy)"
echo CI_MIRROR_BUILDKIT_PREREQUISITES_PASS

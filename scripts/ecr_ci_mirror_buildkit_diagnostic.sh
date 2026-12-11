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
# Static CGO build retaining upstream BuildKit runc tags, including seccomp.
# Build dependencies installed only in the ephemeral hosted runner.
sudo apt-get update
sudo env NEEDRESTART_MODE=l DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends gcc libc6-dev libseccomp-dev pkg-config
# Record the actual static compiler and library inputs; do not restart hosted services.
dpkg-query -W gcc libc6-dev libseccomp-dev pkg-config > "$evidence/runc-build-packages.txt"
(
  cd "$root/runc"
  # go get operates on modules directly; it does not accept -mod.
  go get golang.org/x/net@v0.62.0
  test "$(go list -mod=mod -m -f '{{.Version}}' golang.org/x/net)" = v0.62.0
  go mod download
  go mod verify
  git diff -- go.mod go.sum > "$evidence/runc-module-diff.patch"
  go list -mod=mod -m all > "$evidence/runc-modules.txt"
  CGO_ENABLED=1 go build -mod=mod -trimpath -buildvcs=true \
    -ldflags "-extldflags -static -X main.gitCommit=29dd3dc2b13b4123162e5fe132504bb4b15569f1 -X main.extraVersion=bakata-diagnostic" \
    -tags 'apparmor seccomp netgo cgo static_build osusergo' -o "$root/context/buildkit-runc" .
)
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
python3 scripts/ecr_ci_mirror_derived_scan.py --image "$tag" --out "$RUNNER_TEMP/buildkit-derived-scan" --trivy "$(command -v trivy)"
docker run --rm --network none --entrypoint buildkitd "$tag" --version
docker run --rm --network none --entrypoint buildkit-runc "$tag" --version | tee "$evidence/new-runc-version.txt"
grep -E '^libseccomp:' "$evidence/new-runc-version.txt"
echo CI_MIRROR_BUILDKIT_PREREQUISITES_PASS

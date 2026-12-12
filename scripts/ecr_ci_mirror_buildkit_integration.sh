#!/usr/bin/env bash
# Credential-free hosted diagnostic; never select a global builder or publish images.
set -euo pipefail
umask 077
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted ]]
[[ "$GITHUB_REPOSITORY" == donardi-1997/bakata && "$GITHUB_EVENT_NAME" == pull_request ]]
[[ "$RUNNER_OS" == Linux && "$RUNNER_ARCH" == X64 && "$GITHUB_RUN_ID" =~ ^[0-9]+$ && "$GITHUB_RUN_ATTEMPT" =~ ^[0-9]+$ ]]
[[ -z "${AWS_ACCESS_KEY_ID:-}${AWS_SECRET_ACCESS_KEY:-}${AWS_SESSION_TOKEN:-}${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-}" ]]
test "$(git rev-parse HEAD)" = "$MIRROR_HEAD_SHA"
tag="bakata-ci-diagnostic-buildkit:$GITHUB_RUN_ID"
scan="$RUNNER_TEMP/buildkit-derived-scan"
image_id="$(docker image inspect "$tag" --format '{{.Id}}')"
PYTHONPATH=scripts python3 - "$scan" "$image_id" "$MIRROR_HEAD_SHA" "$tag" <<'PY'
import sys
from pathlib import Path
import ecr_ci_mirror_publish as p
root, image_id, commit, tag = Path(sys.argv[1]), *sys.argv[2:]
receipt = p.read(root / "diagnostic.json")
p.require(receipt["status"] == "derived-scan-pass-not-authorized"
          and receipt["source_commit"] == commit and receipt["image"] == tag
          and receipt["image_id"] == image_id
          and receipt["publication_authorized"] is False
          and receipt["deployment_authorized"] is False, "scan custody mismatch")
report, sbom = root / "vulnerabilities.json", root / "sbom.cdx.json"
p.require(p.hash_file(report) == receipt["report_sha256"]
          and p.hash_file(sbom) == receipt["sbom_sha256"], "scan evidence changed")
p.verify_reports(p.read(report), p.read(sbom), {"config": {"digest": image_id}})
PY
root="$(mktemp -d "$RUNNER_TEMP/buildkit-integration.XXXXXXXX")"
evidence="$RUNNER_TEMP/buildkit-integration-evidence"
mkdir "$evidence" "$root/context"
first="bci-mirror-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT-a"
second="bci-mirror-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT-b"
created=()
cleanup() {
  local name
  for name in "${created[@]}"; do
    docker logs "buildx_buildkit_${name}0" > "$evidence/$name-daemon.log" 2>&1 || true
    docker buildx rm "$name" >> "$evidence/cleanup.log" 2>&1 || true
  done
}
trap cleanup EXIT
# An original synthetic fixture; no dependency on external images or modules in build.
cat > "$root/probe.go" <<'GO'
package main
import ("fmt"; "net"; "os")
func main() {
    if os.Getuid() != 65532 || os.Getgid() != 65532 { panic("unexpected uid/gid") }
    interfaces, err := net.Interfaces()
    if err != nil { panic(err) }
    for _, iface := range interfaces {
        if iface.Flags & net.FlagLoopback == 0 { panic("unexpected non-loopback interface") }
    }
    data, err := os.ReadFile("/out/result.txt")
    if err != nil || string(data) != "seed\n" { panic("unexpected input") }
    if err := os.WriteFile("/out/result.txt", []byte("buildkit-offline-nonroot-pass\n"), 0644); err != nil { panic(err) }
    fmt.Println("BCI_MIRROR_SANDBOX_PASS")
}
GO
export GOTOOLCHAIN=go1.27.5 GOSUMDB=sum.golang.org GOPROXY=https://proxy.golang.org
export GOPRIVATE= GONOSUMDB= GONOPROXY= GOWORK=off GOENV=off GOFLAGS= GOOS=linux GOARCH=amd64 CGO_ENABLED=0
go version | tee "$evidence/go-version.txt"
grep -F 'go1.27.5 linux/amd64' "$evidence/go-version.txt"
go build -trimpath -o "$root/context/probe" "$root/probe.go"
printf 'seed\n' > "$root/context/seed"
cat > "$root/context/Dockerfile" <<'DOCKERFILE'
FROM scratch AS execute
COPY --chmod=0755 probe /probe
COPY --chown=65532:65532 seed /out/result.txt
USER 65532:65532
RUN --network=none ["/probe"]
FROM scratch
COPY --from=execute /out/result.txt /result.txt
DOCKERFILE
chmod 0644 "$root/context/seed"
cp "$root/context/Dockerfile" "$evidence/Dockerfile"
sha256sum "$root/context/probe" > "$evidence/probe.sha256"
docker buildx version > "$evidence/buildx-version.txt"
bootstrap() {
  local name="$1"
  # Never adopt an existing builder; do not --use or change the default context.
  if docker buildx inspect "$name" >/dev/null 2>&1; then
    echo "Unexpected existing builder: $name" >&2
    exit 1
  fi
  docker buildx create --name "$name" --node "${name}0" --driver docker-container \
    --driver-opt "image=$tag" --driver-opt network=none
  created+=("$name")
  docker buildx inspect "$name" --bootstrap | tee "$evidence/$name-inspect.txt"
  test "$(docker inspect "buildx_buildkit_${name}0" --format '{{.Image}}')" = "$image_id"
  test "$(docker inspect "buildx_buildkit_${name}0" --format '{{.HostConfig.NetworkMode}}')" = none
}
bootstrap "$first"
docker buildx build --builder "$first" --platform linux/amd64 --network none \
  --progress plain --cache-to "type=local,dest=$root/cache,mode=max" \
  --output "type=local,dest=$root/output-a" "$root/context" 2>&1 | tee "$evidence/build-a.log"
test "$(cat "$root/output-a/result.txt")" = buildkit-offline-nonroot-pass
grep -F BCI_MIRROR_SANDBOX_PASS "$evidence/build-a.log"
test -s "$root/cache/index.json"
# A fresh builder with a separate state volume proves the imported cache is useful.
bootstrap "$second"
docker buildx build --builder "$second" --platform linux/amd64 --network none \
  --progress plain --cache-from "type=local,src=$root/cache" \
  --output "type=local,dest=$root/output-b" "$root/context" 2>&1 | tee "$evidence/build-b.log"
cmp "$root/output-a/result.txt" "$root/output-b/result.txt"
# Verify the execution stage itself was cached, rather than merely a COPY.
python3 - "$evidence/build-b.log" <<'PY'
import re, sys
log = open(sys.argv[1], encoding="utf-8").read().splitlines()
steps = {m.group(1) for line in log if (m := re.match(r"^#(\d+) .*RUN --network=none", line))}
assert steps, "execution vertex missing"
assert any(re.match(rf"^#{step} CACHED(?:\s|$)", line) for step in steps for line in log), "execution cache hit missing"
PY
sha256sum "$root/output-a/result.txt" "$root/output-b/result.txt" > "$evidence/results.sha256"
printf '%s\n' "$image_id" > "$evidence/image-id.txt"
echo CI_MIRROR_BUILDKIT_INTEGRATION_PASS

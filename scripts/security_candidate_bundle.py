#!/usr/bin/env python3
"""Seal and independently verify CI-only candidate bundles. No registry writes."""
import argparse
import hashlib
import gzip
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
from collections import Counter

TARGETS = {"mariadb", "wordpress-cli", "intelligence", "coordinator", "proxy-aws", "proxy", "live-proxy"}
NEXT_TARGETS = {"mariadb-qa", "wordpress-fpm", "nginx"}
DERIVED_TARGETS = {"bqi-wp-cli", "research-worker", "research-live-worker"}
ALL_TARGETS = TARGETS | NEXT_TARGETS | DERIVED_TARGETS
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
SHA = re.compile(r"[0-9a-f]{40}")
HASH = re.compile(r"[0-9a-f]{64}")


def sha256(path):
    with path.open("rb") as stream:
        return sha256_stream(stream)


def sha256_stream(stream):
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def validate_reports(report, sbom, image_id):
    if not DIGEST.fullmatch(image_id):
        raise ValueError("invalid image identity")
    if report.get("ArtifactType") != "container_image" or report.get("Metadata", {}).get("ImageID") != image_id:
        raise ValueError("scan image identity mismatch")
    results = report.get("Results")
    if not isinstance(results, list) or not results:
        raise ValueError("scan results missing")
    if any(v.get("Severity") in {"HIGH", "CRITICAL"}
           for result in results for v in result.get("Vulnerabilities") or []):
        raise ValueError("high/critical vulnerabilities block packaging")
    properties = sbom.get("metadata", {}).get("component", {}).get("properties", [])
    if sbom.get("bomFormat") != "CycloneDX" or not sbom.get("components") or not any(
            p.get("name") == "aquasecurity:trivy:ImageID" and p.get("value") == image_id for p in properties):
        raise ValueError("SBOM identity/coverage mismatch")


def inspect_archive(path, image_id, tag):
    # Never extract the archive; inspect only its Docker manifest and config blob.
    with tarfile.open(path, "r:gz") as archive:
        entry = archive.getmember("manifest.json")
        if not entry.isfile() or entry.size > 1024 * 1024:
            raise ValueError("invalid Docker manifest")
        manifest = json.load(archive.extractfile(entry))
        if len(manifest) != 1 or manifest[0].get("RepoTags") != [tag]:
            raise ValueError("unexpected archive image or tag")
        config = archive.getmember(manifest[0]["Config"])
        if not config.isfile() or config.size > 10 * 1024 * 1024:
            raise ValueError("invalid image config")
        raw = archive.extractfile(config).read()
        if "sha256:" + hashlib.sha256(raw).hexdigest() != image_id:
            raise ValueError("archive image ID mismatch")
        data = json.loads(raw)
        if data.get("os") != "linux" or data.get("architecture") != "amd64":
            raise ValueError("unexpected platform")
        layers = manifest[0].get("Layers")
        diff_ids = data.get("rootfs", {}).get("diff_ids")
        if not isinstance(layers, list) or not layers or not isinstance(diff_ids, list) or len(layers) != len(diff_ids):
            raise ValueError("archive layer/config mismatch")
        if any(not isinstance(d, str) or not DIGEST.fullmatch(d) for d in diff_ids):
            raise ValueError("invalid rootfs diff ID")
        # Validate the uncompressed layer content against the image config.
        # Docker save can emit raw tar layers or gzip-compressed OCI blobs.
        expected = dict(zip(layers, diff_ids))
        if any(expected[name] != digest for name, digest in zip(layers, diff_ids)):
            raise ValueError("inconsistent repeated layer")
        counts = Counter(m.name for m in archive.getmembers())
        if any(counts[name] != 1 for name in {"manifest.json", manifest[0]["Config"], *layers}):
            raise ValueError("duplicate or missing archive member")
    # A second sequential pass avoids repeatedly seeking backwards in the
    # compressed archive. No extraction or execution of image content.
    seen = set()
    with tarfile.open(path, "r|gz") as archive:
        for member in archive:
            if member.name not in expected:
                continue
            if not member.isfile() or member.name in seen:
                raise ValueError("invalid archive layer")
            stream = archive.extractfile(member)
            # BufferedReader supplies peek without consuming bytes.
            import io
            with io.BufferedReader(stream) as buffered:
                prefix = buffered.peek(4)[:4]
                if prefix.startswith(b"\x1f\x8b"):
                    with gzip.GzipFile(fileobj=buffered) as decoded:
                        digest = sha256_stream(decoded)
                else:
                    digest = sha256_stream(buffered)
            if "sha256:" + digest != expected[member.name]:
                raise ValueError("archive layer digest mismatch")
            seen.add(member.name)
    if seen != set(expected):
        raise ValueError("missing archive layer")


def seal(args):
    target = args.target
    if target not in ALL_TARGETS:
        raise ValueError("unknown candidate")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if not SHA.fullmatch(commit) or commit != os.environ["GITHUB_SHA"]:
        raise ValueError("checkout identity mismatch")
    image_id = subprocess.check_output(
        ["docker", "image", "inspect", args.image, "--format", "{{.Id}}"], text=True).strip()
    validate_reports(read(args.report), read(args.sbom), image_id)
    args.out.mkdir(parents=True, exist_ok=False)
    tag = "bakata-candidate-" + target + ":" + commit
    subprocess.run(["docker", "tag", args.image, tag], check=True)
    archive = args.out / "image.tar.gz"
    with archive.open("wb") as out:
        save = subprocess.Popen(["docker", "save", tag], stdout=subprocess.PIPE)
        try:
            subprocess.run(["gzip", "-n", "-1"], stdin=save.stdout, stdout=out, check=True)
        finally:
            save.stdout.close()
            code = save.wait()
        if code:
            raise ValueError("docker save failed")
    for name, path in (("vulnerabilities.json", args.report), ("sbom.cdx.json", args.sbom),
                       ("Dockerfile", args.recipe), ("build-evidence.txt", args.evidence)):
        shutil.copyfile(path, args.out / name)
    files = {p.name: sha256(p) for p in sorted(args.out.iterdir())}
    manifest = {"schema": 1, "target": target, "source_commit": commit,
                "repository": os.environ["GITHUB_REPOSITORY"], "run_id": os.environ["GITHUB_RUN_ID"],
                "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"], "platform": "linux/amd64",
                "image_id": image_id, "tag": tag, "sha256": files}
    write(args.out / "manifest.json", manifest)
    verify(args.out, commit, manifest["repository"], manifest["run_id"], manifest["run_attempt"])


def verify(root, commit, repository, run_id, attempt):
    m = read(root / "manifest.json")
    target = m.get("target")
    if (target not in ALL_TARGETS or m.get("schema") != 1 or m.get("source_commit") != commit
            or m.get("repository") != repository or m.get("run_id") != run_id
            or m.get("run_attempt") != attempt or m.get("platform") != "linux/amd64"
            or m.get("tag") != "bakata-candidate-" + target + ":" + commit):
        raise ValueError("candidate provenance mismatch")
    expected = {"image.tar.gz", "vulnerabilities.json", "sbom.cdx.json", "Dockerfile", "build-evidence.txt"}
    if set(m["sha256"]) != expected or {p.name for p in root.iterdir()} != expected | {"manifest.json"}:
        raise ValueError("unexpected bundle contents")
    for name, digest in m["sha256"].items():
        p = root / name
        if p.is_symlink() or not p.is_file() or not HASH.fullmatch(digest) or sha256(p) != digest:
            raise ValueError("bundle checksum mismatch: " + name)
    validate_reports(read(root / "vulnerabilities.json"), read(root / "sbom.cdx.json"), m["image_id"])
    inspect_archive(root / "image.tar.gz", m["image_id"], m["tag"])
    return m


def index(root, out, commit, repository, run_id, attempt, targets=TARGETS, prefix='candidate-bundle'):
    entries = {}
    for directory in sorted(root.iterdir()):
        if not directory.is_dir() or directory.is_symlink():
            raise ValueError("unexpected artifact directory")
        m = verify(directory, commit, repository, run_id, attempt)
        if m["target"] in entries:
            raise ValueError("duplicate candidate")
        expected = f"{prefix}-{m['target']}-{run_id}-{attempt}"
        if directory.name != expected:
            raise ValueError("unexpected artifact name")
        entries[m["target"]] = {"artifact": expected, "manifest_sha256": sha256(directory / "manifest.json"),
                                "image_id": m["image_id"], "archive_sha256": m["sha256"]["image.tar.gz"]}
    if set(entries) != targets:
        raise ValueError("incomplete candidate set")
    write(out, {"schema": 1, "source_commit": commit, "repository": repository, "run_id": run_id,
                "run_attempt": attempt, "platform": "linux/amd64", "candidates": entries,
                "status": "verified-ci-candidates-not-deployment-approved"})



def provenance():
    return {"source_commit": os.environ["GITHUB_SHA"], "repository": os.environ["GITHUB_REPOSITORY"],
            "run_id": os.environ["GITHUB_RUN_ID"], "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"]}


STORE_TARGETS = {"mariadb-qa", "wordpress-fpm", "wordpress-cli", "nginx"}


def image_id(image):
    return subprocess.check_output(["docker", "image", "inspect", image, "--format", "{{.Id}}"], text=True).strip()


def receipt(out, config, override):
    aliases = {"mariadb-qa": ("db", "db"), "wordpress-fpm": ("fpm", "wordpress"),
               "wordpress-cli": ("cli", None), "nginx": ("http", "http")}
    ids = {}
    for target, (alias, service) in aliases.items():
        identity = image_id("bakata-fpm-" + alias + ":local")
        if not DIGEST.fullmatch(identity):
            raise ValueError("invalid store image ID")
        if service:
            container = subprocess.check_output(["docker", "compose", "ps", "-q", service], text=True).strip()
            running = subprocess.check_output(["docker", "inspect", container, "--format", "{{.Image}}"], text=True).strip()
            if running != identity:
                raise ValueError("running store image mismatch")
        ids[target] = identity
    write(out, {"schema": 1, **provenance(), "image_ids": ids, "nginx_config_sha256": sha256(config),
                "compose_override_sha256": sha256(override), "tests": "http-cart-checkout-accessibility-negative-passed"})


def validate_index(data, expected, prefix, prov):
    if any(data.get(key) != val for key, val in prov.items()) or data.get("schema") != 1 or data.get("platform") != "linux/amd64" or data.get("status") != "verified-ci-candidates-not-deployment-approved":
        raise ValueError("index provenance mismatch")
    entries = data["candidates"]
    if set(entries) != expected:
        raise ValueError("index target set mismatch")
    for target, entry in entries.items():
        if (not DIGEST.fullmatch(entry["image_id"]) or not HASH.fullmatch(entry["manifest_sha256"])
                or not HASH.fullmatch(entry["archive_sha256"])
                or entry["artifact"] != f"{prefix}-{target}-{prov['run_id']}-{prov['run_attempt']}"):
            raise ValueError("index entry mismatch")
    return entries


def validate_receipt(data, entries, prov, config_hash, override_hash):
    if (data.get("schema") != 1 or any(data.get(k) != v for k, v in prov.items())
            or data.get("tests") != "http-cart-checkout-accessibility-negative-passed"
            or data.get("image_ids") != {target: entries[target]["image_id"] for target in STORE_TARGETS}
            or data.get("nginx_config_sha256") != config_hash or data.get("compose_override_sha256") != override_hash):
        raise ValueError("store receipt mismatch")


def combine(base, next_index, derived_index, evidence, nginx, out):
    prov = provenance()
    entries = validate_index(read(base), TARGETS, "candidate-bundle", prov)
    entries.update(validate_index(read(next_index), NEXT_TARGETS, "next-candidate-bundle", prov))
    entries.update(validate_index(read(derived_index), DERIVED_TARGETS, "derived-candidate-bundle", prov))
    receipt_path = evidence / "integration-receipt.json"
    config_hash = sha256(evidence / "default.conf")
    override_hash = sha256(evidence / "compose-override.yaml")
    validate_receipt(read(receipt_path), entries, prov, config_hash, override_hash)
    if config_hash != sha256(Path("infra/security-candidates/nginx-wordpress.conf")):
        raise ValueError("tracked Nginx config mismatch")
    m = verify(nginx, prov["source_commit"], prov["repository"], prov["run_id"], prov["run_attempt"])
    if (m["target"] != "nginx" or sha256(nginx / "manifest.json") != entries["nginx"]["manifest_sha256"]
            or m["image_id"] != entries["nginx"]["image_id"] or m["sha256"]["image.tar.gz"] != entries["nginx"]["archive_sha256"]
            or "integration-receipt-sha256=" + sha256(receipt_path) not in (nginx / "build-evidence.txt").read_text().splitlines()):
        raise ValueError("receipt not bound to sealed Nginx image")
    write(out, {"schema": 1, **prov, "platform": "linux/amd64", "candidates": entries,
                "input_index_sha256": {"base": sha256(base), "next": sha256(next_index),
                                       "derived": sha256(derived_index)},
                "integration_receipt_sha256": sha256(receipt_path), "nginx_config_sha256": config_hash,
                "compose_override_sha256": override_hash,
                "status": "verified-ci-candidates-not-deployment-approved"})

def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("seal")
    s.add_argument("--target", required=True, choices=sorted(ALL_TARGETS))
    s.add_argument("--image", required=True)
    for name in ("out", "report", "sbom", "recipe", "evidence"):
        s.add_argument("--" + name, type=Path, required=True)
    i = sub.add_parser("index")
    i.add_argument("--root", type=Path, required=True)
    i.add_argument("--out", type=Path, required=True)
    i.add_argument("--next", action="store_true")
    i.add_argument("--derived", action="store_true")
    v = sub.add_parser("verify-one")
    v.add_argument("--root", type=Path, required=True)
    v.add_argument("--target", choices=sorted(ALL_TARGETS), required=True)
    r = sub.add_parser("receipt")
    for name in ("out", "config", "override"):
        r.add_argument("--" + name, type=Path, required=True)
    c = sub.add_parser("combine")
    for name in ("base", "next-index", "derived-index", "evidence", "nginx", "out"):
        c.add_argument("--" + name, type=Path, required=True)
    args = p.parse_args()
    if args.command == "seal":
        seal(args)
    elif args.command == "receipt":
        receipt(args.out, args.config, args.override)
    elif args.command == "combine":
        combine(args.base, args.next_index, args.derived_index, args.evidence, args.nginx, args.out)
    elif args.command == "verify-one":
        m = verify(args.root, os.environ["GITHUB_SHA"], os.environ["GITHUB_REPOSITORY"],
                   os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"])
        if m["target"] != args.target:
            raise ValueError("unexpected candidate target")
        print(m["tag"])
    else:
        if args.next and args.derived:
            raise ValueError("candidate index target groups are mutually exclusive")
        targets, prefix = (
            (NEXT_TARGETS, "next-candidate-bundle") if args.next else
            (DERIVED_TARGETS, "derived-candidate-bundle") if args.derived else
            (TARGETS, "candidate-bundle")
        )
        index(args.root, args.out, os.environ["GITHUB_SHA"], os.environ["GITHUB_REPOSITORY"],
              os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"],
              targets, prefix)


if __name__ == "__main__":
    main()

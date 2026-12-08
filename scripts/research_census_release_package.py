#!/usr/bin/env python3
"""Build a deterministic census runtime package from a reviewed Git commit.

Local build only: no AWS calls, private keys, host installation, timer
activation, provider requests, or policy approval. Historical boot package
and installed production release are not modified.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import stat
import zipfile

from research_boot_release_package import collect_modules, git, SHA, MAX

ROOT = "/opt/bakata/research-census/releases/"
INFRA = "infra/research-worker/"
SERVICE = "systemd/bakata-catalog-census.service"
TIMER = "systemd/bakata-catalog-census.timer"
DROP = "systemd/bakata-live-egress-stop.service.d/30-catalog-census.conf"
PUBLISHER = "catalog-census-publication.php"
CONTROLLER = "catalog-census-controller.template.json"
INITIAL = "catalog-census-policy.initial.example.json"
MODULE = "services/intelligence/intelligence/research_live_census_boot.py"
ASSETS = (SERVICE, TIMER, DROP, PUBLISHER, CONTROLLER, INITIAL)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def collect(commit):
    files = collect_modules(commit, ("__init__", "catalog_census_runtime",
                                     "catalog_census_coordinator", "research_live_census_boot"),
                            ("research_live_pki.py", "research_live_guarded_service.py"))
    result = {"release/"+name: raw for name, raw in files.items()}
    for name in ASSETS:
        raw = git("show", commit+":"+INFRA+name)
        if name == SERVICE:
            raw = raw.replace(b"/opt/bakata/research", (ROOT+commit).encode())
            before = b"ExecStart=/usr/bin/python3 -m intelligence.catalog_census_runtime\n"
            if raw.count(before) != 1:
                raise ValueError("Unexpected service invocation")
            raw = raw.replace(before, before.rstrip()+b" --publisher "+
                              (ROOT+commit+"/"+INFRA+PUBLISHER).encode()+b"\n")
        if name in (PUBLISHER,):
            result["release/"+INFRA+name] = raw
        else:
            result["deployment/"+name] = raw
    result["boot/research_live_census_boot.py"] = files[MODULE]
    policy = json.loads(result["deployment/"+INITIAL])
    template = json.loads(result["deployment/"+CONTROLLER])
    if (policy["approved"] is not False or policy["valid_until"] is not None
            or policy["approval_ref"] is not None or policy["total_request_budget"] != 100
            or policy["max_catalog_page"] != 100 or policy["goal_unique_products"] != 1000
            or any(template["Resources"][name]["Properties"]["Enabled"] is not False
                   for name in ("ControllerAnchor", "ControllerProfile"))):
        raise ValueError("Package must not grant live authority")
    return result


def pack(commit):
    if not SHA.fullmatch(commit):
        raise ValueError("Exact commit required")
    files = collect(commit)
    manifest = {"schema":"bakata-census-release-v1", "commit":commit,
                "files":{name:sha(raw) for name,raw in sorted(files.items())}}
    files["manifest.json"] = json.dumps(manifest, sort_keys=True, separators=(",",":")).encode()+b"\n"
    stream = io.BytesIO()
    with zipfile.ZipFile(stream,"w",compression=zipfile.ZIP_STORED) as z:
        for name,raw in sorted(files.items()):
            entry = zipfile.ZipInfo(name, date_time=(1980,1,1,0,0,0))
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG|0o600)<<16
            z.writestr(entry,raw)
    raw = stream.getvalue()
    if len(raw)>MAX:
        raise ValueError("Package exceeds bound")
    return raw


def verify(raw, commit, digest):
    if len(raw)>MAX or sha(raw)!=digest:
        raise ValueError("Package digest mismatch")
    expected = collect(commit)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        entries = z.infolist()
        names = [e.filename for e in entries]
        if (len(names)!=len(set(names)) or set(names)!=set(expected)|{"manifest.json"}
                or sum(e.file_size for e in entries)>MAX
                or any(stat.S_IFMT(e.external_attr>>16)!=stat.S_IFREG for e in entries)):
            raise ValueError("Unexpected package inventory")
        manifest = json.loads(z.read("manifest.json"))
        if manifest != {"schema":"bakata-census-release-v1","commit":commit,
                        "files":{name:sha(value) for name,value in expected.items()}}:
            raise ValueError("Manifest mismatch")
        if any(z.read(name)!=value for name,value in expected.items()):
            raise ValueError("Source content mismatch")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit",required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    raw=pack(args.commit)
    if raw!=pack(args.commit):
        raise ValueError("Non-deterministic package")
    digest=sha(raw)
    manifest=verify(raw,args.commit,digest)
    with args.output.open("xb") as f:
        f.write(raw)
    print(json.dumps({"state":"CENSUS_RELEASE_PACKAGE_VERIFIED","commit":args.commit,
                      "sha256":digest,"files":len(manifest["files"]),"bytes":len(raw),
                      "activation":False},sort_keys=True))


if __name__=="__main__":
    main()

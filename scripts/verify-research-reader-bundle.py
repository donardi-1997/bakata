#!/usr/bin/env python3
"""Verify a synthetic candidate manifest and optionally its archive bytes.

The all-jobs-success receipt is a CI gate, not a live execution approval.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tarfile
from pathlib import PurePosixPath

DB_REF="mariadb@sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5"
KEYS={"schema","checkout","head","base","run_id","attempt","images",
      "database_reference","provider_calls","scope","files"}
LIMITS={"reader-images.tar.gz":2*1024**3,"reader-service.tar.gz":32*1024**2}


def unique(pairs):
    result={}
    for k,v in pairs:
        if k in result:
            raise ValueError("Duplicate manifest key")
        result[k]=v
    return result


def regular(path,limit):
    s=path.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or not 0<s.st_size<=limit:
        raise ValueError("Unexpected bundle file")
    return s.st_size


def verify_image_archive(path, images):
    """Require three exact config digests and no repository tags in docker save."""
    expected=set(images.values())
    config_paths={}
    entries=set()
    records=None
    total=0
    with tarfile.open(path,"r|gz") as archive:
        for entry in archive:
            name=entry.name
            p=PurePosixPath(name)
            if p.is_absolute() or ".." in p.parts or name in entries or len(entries)>=100000:
                raise ValueError("Unsafe or duplicate Docker archive entry")
            entries.add(name)
            if entry.isdir():
                continue
            if not entry.isfile():
                raise ValueError("Unexpected Docker archive member type")
            total+=entry.size
            if total>8*1024**3:
                raise ValueError("Docker archive expansion exceeds budget")
            if name=="manifest.json":
                if entry.size>1024*1024:
                    raise ValueError("Docker manifest too large")
                records=json.load(archive.extractfile(entry),object_pairs_hook=unique)
            elif entry.size<=1024*1024:
                # Docker classic and OCI-compatible saves use config digest filenames.
                match=re.fullmatch(r"(?:blobs/sha256/)?([0-9a-f]{64})(?:\\.json)?",name)
                if match and "sha256:"+match.group(1) in expected:
                    raw=archive.extractfile(entry).read()
                    ident="sha256:"+hashlib.sha256(raw).hexdigest()
                    if ident not in expected or ident!="sha256:"+match.group(1):
                        raise ValueError("Image config digest mismatch")
                    config_paths[name]=ident
    if not isinstance(records,list) or len(records)!=3:
        raise ValueError("Exact three-image Docker archive required")
    observed=[]
    for record in records:
        if (not isinstance(record,dict) or record.get("RepoTags") not in (None,[])
                or record.get("Config") not in config_paths
                or not isinstance(record.get("Layers"),list)
                or not record["Layers"]
                or any(not isinstance(layer,str) or layer not in entries for layer in record["Layers"])):
            raise ValueError("Unexpected image archive manifest or repository tag")
        observed.append(config_paths[record["Config"]])
    if set(observed)!=expected or len(set(observed))!=3:
        raise ValueError("Docker image identities do not match manifest")


def verify(root,*,manifest_only=False):
    p=root/"manifest.json"
    regular(p,16384)
    manifest=json.loads(p.read_text(encoding="utf-8"),object_pairs_hook=unique)
    if (not isinstance(manifest,dict) or set(manifest)!=KEYS
            or manifest["schema"]!="bakata-reader-synthetic-bundle-v2"
            or manifest["scope"]!="synthetic-only" or type(manifest["provider_calls"]) is not int
            or manifest["provider_calls"]!=0 or manifest["database_reference"]!=DB_REF):
        raise ValueError("Unexpected candidate scope")
    for field in ("checkout","head","base"):
        if not isinstance(manifest[field],str) or not re.fullmatch(r"[0-9a-f]{40}",manifest[field]):
            raise ValueError("Invalid source binding")
    for field in ("run_id","attempt"):
        if not isinstance(manifest[field],str) or not re.fullmatch(r"[1-9][0-9]{0,19}",manifest[field]):
            raise ValueError("Invalid CI binding")
    images=manifest["images"]
    if (not isinstance(images,dict) or set(images)!={"worker","database","proxy"}
            or any(not isinstance(i,str) or not re.fullmatch(r"sha256:[0-9a-f]{64}",i)
                   for i in images.values()) or len(set(images.values()))!=3):
        raise ValueError("Unexpected image binding")
    files=manifest["files"]
    if not isinstance(files,dict) or set(files)!=set(LIMITS):
        raise ValueError("Unexpected bundle file set")
    for name,limit in LIMITS.items():
        info=files[name]
        if (not isinstance(info,dict) or set(info)!={"bytes","sha256"}
                or type(info["bytes"]) is not int or not 0<info["bytes"]<=limit
                or not isinstance(info["sha256"],str) or not re.fullmatch(r"[0-9a-f]{64}",info["sha256"])):
            raise ValueError("Invalid bundle file record")
        if not manifest_only:
            path=root/name
            if regular(path,limit)!=info["bytes"]:
                raise ValueError("Bundle byte count mismatch")
            with path.open("rb") as f:
                if hashlib.file_digest(f,"sha256").hexdigest()!=info["sha256"]:
                    raise ValueError("Bundle checksum mismatch")
    if not manifest_only:
        verify_image_archive(root/"reader-images.tar.gz",images)
    return manifest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    parser.add_argument("--manifest-only",action="store_true")
    parser.add_argument("--bind-ci",action="store_true")
    args=parser.parse_args()
    m=verify(args.directory,manifest_only=args.manifest_only)
    if args.bind_ci:
        event=json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        pr=event.get("pull_request",{})
        commit=os.environ["GITHUB_SHA"]
        expected={"checkout":commit,"head":pr.get("head",{}).get("sha",commit),
                  "base":pr.get("base",{}).get("sha",commit),
                  "run_id":os.environ["GITHUB_RUN_ID"],"attempt":os.environ["GITHUB_RUN_ATTEMPT"]}
        if any(m[k]!=v for k,v in expected.items()):
            raise ValueError("Bundle CI binding mismatch")
    print("Synthetic bundle manifest verified" if args.manifest_only else "Synthetic bundle bytes verified")


if __name__=="__main__":main()

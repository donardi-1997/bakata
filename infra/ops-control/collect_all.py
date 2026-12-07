#!/usr/bin/env python3
"""Single-pass orchestration of the existing P0/P1/P2 collectors.

No token or manifest is downloaded or handled by this wrapper. Each collector
owns its source checks and conditional S3 publication. Run only one instance
through an operator or a separately reviewed scheduler.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parent
GROUPS={"fast":("p0","p2"),"slow":("p1",),"all":("p0","p1","p2")}

def collect(group,profile,publish=False,costs=False,manifest=None,runner=subprocess.run):
    if group not in GROUPS or not profile or (costs and group=="fast") or (manifest and group=="fast"):
        raise ValueError("invalid-collection-options")
    results={}
    for key in GROUPS[group]:
        cmd=[sys.executable,str(ROOT/("collect_"+key+".py")),"--profile",profile]
        if publish:
            cmd.append("--publish")
        if key=="p1":
            if costs: cmd.append("--costs")
            if manifest: cmd.extend(("--manifest",str(manifest)))
        try:
            result=runner(cmd,check=False,capture_output=True,timeout=240)
            if result.returncode!=0:
                results[key]={"state":"blocked-or-reconciliation-required"}
                continue
            payload=json.loads(result.stdout)
            evidence=payload.get("evidence")
            version=payload.get("published_version")
            if (not isinstance(evidence,dict) or evidence.get("schema")!="bakata-control-"+key+"-v1"
                or (publish and (not isinstance(version,str) or not version or version=="null"))
                or (not publish and version is not None)):
                raise ValueError("invalid-collector-result")
            results[key]={"state":"published" if publish else "observed","captured":evidence.get("captured"),
                          "published_version":version}
        except (OSError,ValueError,TypeError,AttributeError,subprocess.SubprocessError):
            # Never retry a possibly completed write or emit raw subprocess output.
            results[key]={"state":"blocked-or-reconciliation-required"}
    return {"decision":"complete" if all(x["state"] in ("published","observed") for x in results.values()) else "partial",
            "collectors":results}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile",default="bakata")
    parser.add_argument("--group",choices=GROUPS,default="all")
    parser.add_argument("--publish",action="store_true")
    parser.add_argument("--costs",action="store_true")
    parser.add_argument("--manifest",type=Path)
    args=parser.parse_args()
    try:
        result=collect(args.group,args.profile,args.publish,args.costs,args.manifest)
    except ValueError:
        parser.error("Invalid group or options")
    print(json.dumps(result,indent=2))
    return 0 if result["decision"]=="complete" else 2

if __name__=="__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Deterministically generate inline Lambda code per collector mode."""
import json
import re
from pathlib import Path

ROOT=Path(__file__).resolve().parent
MODES={"Fast":{"fresh_host","NoRedirect","get","probe","ci","agents"},
       "Slow":{"backup","cached_cost","repository_activity","NoRedirect","get"},
       "Billing":{"costs"}}
COMMON={"client","key","decode_object","read","write","optional","handler"}

def inline(source,mode):
    parts=re.split(r"(?=^(?:def|class) [A-Za-z_]\w*[(:])",source,flags=re.M)
    # Every top-level function/class must be explicitly assigned.
    known=COMMON|set().union(*MODES.values())
    names=[re.match(r"(?:def|class) ([A-Za-z_]\w*)",p).group(1) for p in parts[1:]]
    if set(names)!=known or len(names)!=len(known):
        raise ValueError("collector packaging assignments")
    selected=COMMON|MODES[mode]
    body=parts[0]+"".join(p for p,n in zip(parts[1:],names) if n in selected)
    marker='    mode=os.environ["MODE"]\n'
    if body.count(marker)!=1:
        raise ValueError("collector mode marker")
    body=body.replace(marker,marker+'    if mode!='+repr(mode.lower())+': raise ValueError("wrong collector mode")\n')
    compile(body,"<collector-"+mode+">","exec")
    return body

def render(template,source):
    for mode in MODES:
        template["Resources"][mode+"Function"]["Properties"]["Code"]["ZipFile"]=inline(source,mode)
    return json.dumps(template,ensure_ascii=False,separators=(",",":"))+"\n"

if __name__=="__main__":
    path=ROOT/"collectors-template.json"
    result=render(json.loads(path.read_text()),(ROOT/"cloud_collector.py").read_text())
    if len(result.encode("utf-8"))>=51200:
        raise SystemExit("collector template exceeds direct API limit")
    path.write_text(result,encoding="utf-8")

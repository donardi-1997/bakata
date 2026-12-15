#!/usr/bin/env python3
"""Deterministically generate inline Lambda code per collector mode."""
import json
import re
from pathlib import Path

ROOT=Path(__file__).resolve().parent
MODES={"Fast":{"fresh_host","NoRedirect","get","probe","ci","agents"},
       "Slow":{"backup","backup_verification","cached_cost","repository_activity","NoRedirect","get"},
       "Billing":{"costs"}}
COMMON={"client","key","decode_object","read","write","optional","handler"}

def _compact(body):
    # Drop the single-line module docstring, comment-only/blank lines and any
    # header assignment the selected body never references. This keeps each
    # mode's inline code within the direct template size limit without
    # changing semantics; compile() below revalidates the result.
    if body.count('"""')>2:
        raise ValueError("collector multi-line string unsupported")
    lines=body.splitlines()
    lines=[line for line in lines if line.strip() and not line.strip().startswith("#")]
    if lines and lines[0].strip().startswith('"""') and lines[0].strip().endswith('"""') and len(lines[0].strip())>=6:
        lines=lines[1:]
    at=next((i for i,l in enumerate(lines) if l.startswith(("def ","class "))),len(lines))
    rest="\n".join(lines[at:])
    kept=[]
    for line in lines[:at]:
        match=re.match(r"([A-Za-z_]\w*)=",line)
        if match and not re.search(r"\b"+re.escape(match.group(1))+r"\b",rest):
            continue
        kept.append(line)
    return "\n".join(kept+lines[at:])+"\n"

def inline(source,mode):
    parts=re.split(r"(?=^(?:def|class) [A-Za-z_]\w*[(:])",source,flags=re.M)
    # Every top-level function/class must be explicitly assigned.
    known=COMMON|set().union(*MODES.values())
    names=[re.match(r"(?:def|class) ([A-Za-z_]\w*)",p).group(1) for p in parts[1:]]
    if set(names)!=known or len(names)!=len(known):
        raise ValueError("collector packaging assignments")
    selected=COMMON|MODES[mode]
    body=parts[0]+"".join(p for p,n in zip(parts[1:],names) if n in selected)
    body=_compact(body)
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

#!/usr/bin/env python3
"""Read-only BBA QA and operational alarm collector; no agent executions."""
import argparse
import datetime as dt
import json
import subprocess

from collect_p0 import ACCOUNT, aws, publish

KEY="observability/p2/current.json"
MACHINE="arn:aws:states:us-east-1:765761474007:stateMachine:bakata-bba-qa"
SCHEDULE="bakata-bba-qa-daily"
ALARMS={"bakata-bba-qa-blocked-agents":"blocked-agents",
        "bakata-bba-qa-runtime-errors":"runtime-errors",
        "bakata-bba-qa-schedule-dropped-invocations":"dropped-invocations",
        "bakata-bba-qa-schedule-target-errors":"schedule-target-errors"}
STATES=("RUNNING","SUCCEEDED","FAILED","TIMED_OUT","ABORTED","PENDING_REDRIVE")
ERRORS=(ValueError,KeyError,TypeError,OSError,subprocess.SubprocessError)

def agents(profile):
    result={"scope":"qa","schedule":"unknown","executions":None,"alarms":{}}
    try:
        row=aws(profile,"scheduler","get-schedule","--name",SCHEDULE,"--group-name","default")
        if row["Name"]==SCHEDULE and row["GroupName"]=="default" and row["Target"]["Arn"]==MACHINE and row["State"] in ("ENABLED","DISABLED"):
            result["schedule"]=row["State"]
    except ERRORS:
        pass
    try:
        rows=aws(profile,"stepfunctions","list-executions","--state-machine-arn",MACHINE,"--max-results","10","--no-paginate")["executions"]
        if len(rows)>10 or any(r["stateMachineArn"]!=MACHINE or r["status"] not in STATES for r in rows):
            raise ValueError("invalid-executions")
        counts={s:sum(r["status"]==s for r in rows) for s in STATES}
        result["executions"]={"sample_count":len(rows),"counts":counts,
                              "latest_start":rows[0]["startDate"] if rows else None}
    except ERRORS:
        pass
    try:
        rows=aws(profile,"cloudwatch","describe-alarms","--alarm-names",*ALARMS,"--no-paginate")["MetricAlarms"]
        for row in rows:
            name=row.get("AlarmName")
            if name in ALARMS and row.get("StateValue") in ("OK","ALARM","INSUFFICIENT_DATA"):
                result["alarms"][ALARMS[name]]=row["StateValue"]
    except ERRORS:
        pass
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile",default="bakata")
    p.add_argument("--publish",action="store_true")
    args=p.parse_args()
    try:
        if aws(args.profile,"sts","get-caller-identity").get("Account")!=ACCOUNT:
            raise ValueError("wrong-account")
        captured=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        evidence={"schema":"bakata-control-p2-v1","captured":captured,"agents":agents(args.profile)}
        version=publish(args.profile,evidence,key=KEY) if args.publish else None
        print(json.dumps({"evidence":evidence,"published_version":version},indent=2))
        return 0
    except ERRORS:
        print(json.dumps({"state":"blocked-or-reconciliation-required"}))
        return 2

if __name__=="__main__":
    raise SystemExit(main())

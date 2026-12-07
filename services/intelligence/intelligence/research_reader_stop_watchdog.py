"""Disable-only independent reader watchdog candidate.

Build and verify two one-shot AWS Scheduler targets. No enable operation,
session creation, secret retrieval or provider call. A future trusted operator
must independently verify closure; scheduling is not a hard real-time lease.
"""
from datetime import datetime, timezone
import json
import re

from .research_reader_identity import ACCOUNT, REGION, ANCHOR, PROFILE

GROUP="bakata-prod-reader-stop"
ACTIONS=(("profile","disableProfile","ProfileId",PROFILE.rsplit("/",1)[1]),
         ("anchor","disableTrustAnchor","TrustAnchorId",ANCHOR.rsplit("/",1)[1]))


def requests(run,at,role_arn,*,now):
    if (not isinstance(run,str) or not re.fullmatch(r"reader-[0-9a-f]{16}",run)
            or not isinstance(role_arn,str)
            or not re.fullmatch(r"arn:aws:iam::"+ACCOUNT+r":role/[A-Za-z0-9+=,.@_-]{1,64}",role_arn)
            or not isinstance(at,datetime) or not isinstance(now,datetime)
            or at.tzinfo!=timezone.utc or now.tzinfo!=timezone.utc
            or at.second or at.microsecond or not 120<=(at-now).total_seconds()<=600):
        raise ValueError("Exact bounded watchdog scope required")
    return [
        {"Name":run+"-"+kind,"GroupName":GROUP,
         "ScheduleExpression":"at("+at.strftime("%Y-%m-%dT%H:%M:%S")+")",
         "ScheduleExpressionTimezone":"UTC","State":"ENABLED",
         "FlexibleTimeWindow":{"Mode":"OFF"},"ActionAfterCompletion":"NONE",
         "Target":{"Arn":"arn:aws:scheduler:::aws-sdk:rolesanywhere:"+action,
                   "RoleArn":role_arn,"Input":json.dumps({key:ident},separators=(",",":")),
                   "RetryPolicy":{"MaximumEventAgeInSeconds":300,"MaximumRetryAttempts":3}}}
        for kind,action,key,ident in ACTIONS]


def verify_schedule(observed,expected):
    if not isinstance(observed,dict):
        raise ValueError("Missing watchdog schedule")
    for key in ("Name","GroupName","ScheduleExpression","ScheduleExpressionTimezone",
                "State","FlexibleTimeWindow","ActionAfterCompletion"):
        if observed.get(key)!=expected[key]:
            raise ValueError("Watchdog schedule drift")
    target=observed.get("Target")
    if (not isinstance(target,dict) or set(target)!=set(expected["Target"])
            or any(target[k]!=expected["Target"][k] for k in target if k!="Input")
            or json.loads(target["Input"])!=json.loads(expected["Target"]["Input"])):
        raise ValueError("Watchdog target drift")
    return True


def arm(client,run,at,role_arn,*,now):
    """Create both schedules then independently read each back.

    On partial failure leave any successful disable schedule in place and
    fail closed. No delete/update/enable or retry here. Caller must serialize
    activations, verify the execution role/policy, and exclude prior schedules.
    """
    planned=requests(run,at,role_arn,now=now)
    for item in planned:
        result=client.create_schedule(**item)
        arn=f"arn:aws:scheduler:{REGION}:{ACCOUNT}:schedule/{GROUP}/{item['Name']}"
        if not isinstance(result,dict) or result.get("ScheduleArn")!=arn:
            raise ValueError("Watchdog creation uncertain")
    for item in planned:
        actual=client.get_schedule(Name=item["Name"],GroupName=GROUP)
        verify_schedule(actual,item)
    return {"state":"disable-watchdog-armed","run":run,"scheduled_utc":at.isoformat(),
            "targets":2,"activation":False}

"""Offline invariants for the dormant pair-controller IAM boundary.

Security-relevant fields are compared *exactly* against reviewed values, so any
widening (extra condition, resource, action, role, policy resource) fails and
must be reviewed deliberately. Structural only: no evaluation against AWS.
"""
import copy
import json
from pathlib import Path
import unittest

INFRA = Path(__file__).resolve().parents[1] / "infra" / "research-aws"
TEMPLATE = json.loads((INFRA / "pair-controller.json").read_text())
FOUNDATION = json.loads((INFRA / "foundation.json").read_text())
PROXY = json.loads((INFRA / "proxy-task.json").read_text())

ON = "PairControllerEnabled"
ROLE_ARN = {"Fn::Sub": "arn:${AWS::Partition}:iam::${AWS::AccountId}:role/${AWS::StackName}-pair-controller"}
TABLE_ARN = {"Fn::Sub": "arn:${AWS::Partition}:dynamodb:${AWS::Region}:${AWS::AccountId}:table/${AWS::StackName}-pair-ledger"}
TASKS = {"Fn::Sub": ["arn:${AWS::Partition}:ecs:${AWS::Region}:${AWS::AccountId}:task/${Name}/*",
                     {"Name": {"Fn::Select": [1, {"Fn::Split": [":cluster/", {"Ref": "ClusterArn"}]}]}}]}
CLUSTER = {"ArnEquals": {"ecs:cluster": {"Ref": "ClusterArn"}}}
PURPOSE = {"bakata:purpose": "research-fixture"}

EXPECTED_STATEMENTS = {
    "RunOnlyReviewedDefinitions": {
        "Effect": "Allow", "Action": "ecs:RunTask",
        "Resource": [{"Ref": "WorkerTaskDefinitionArn"}, {"Ref": "ProxyTaskDefinitionArn"}],
        "Condition": {**CLUSTER, "StringEquals": {"aws:RequestTag/bakata:purpose": "research-fixture"},
                      "ForAllValues:StringEquals": {"aws:TagKeys": ["bakata:purpose", "bakata:role", "bakata:run", "bakata:until"]}}},
    "NeverExecuteCommand": {
        "Effect": "Deny", "Action": "ecs:RunTask", "Resource": "*",
        "Condition": {"StringEquals": {"ecs:enable-execute-command": "true"}}},
    "TagOnlyAtLaunch": {
        "Effect": "Allow", "Action": "ecs:TagResource", "Resource": TASKS,
        "Condition": {"StringEquals": {"ecs:CreateAction": "RunTask"}}},
    "ObserveAndStopResearchTasks": {
        "Effect": "Allow", "Action": ["ecs:DescribeTasks", "ecs:StopTask"], "Resource": TASKS,
        "Condition": {**CLUSTER, "StringEquals": {"ecs:ResourceTag/bakata:purpose": "research-fixture"}}},
    "ListOnlyResearchCluster": {
        "Effect": "Allow", "Action": "ecs:ListTasks", "Resource": "*", "Condition": CLUSTER},
    "PassOnlyReviewedTaskRoles": {
        "Effect": "Allow", "Action": "iam:PassRole",
        "Resource": [{"Ref": "WorkerTaskRoleArn"}, {"Ref": "WorkerExecutionRoleArn"},
                     {"Ref": "ProxyExecutionRoleArn"}, {"Ref": "ProxyTaskRoleArn"}],
        "Condition": {"StringEquals": {"iam:PassedToService": "ecs-tasks.amazonaws.com"}}},
    "AppendOnlyPairLedger": {
        "Effect": "Allow",
        "Action": ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:PutItem"],
        "Resource": {"Fn::GetAtt": ["PairLedger", "Arn"]},
        "Condition": {"ForAllValues:StringLike": {"dynamodb:LeadingKeys": ["PAIR#*"]},
                      "Null": {"dynamodb:LeadingKeys": "false"}}},
    "OwnLogsOnly": {
        "Effect": "Allow", "Action": ["logs:CreateLogStream", "logs:PutLogEvents"],
        "Resource": {"Fn::Sub": "arn:${AWS::Partition}:logs:${AWS::Region}:${AWS::AccountId}:log-group:${ControllerLogs}:log-stream:*"}},
}
EXPECTED_LEDGER_POLICY = {"Version": "2012-10-17", "Statement": [{
    "Sid": "OnlyPairControllerWrites", "Effect": "Deny", "Principal": "*",
    "Action": ["dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:BatchWriteItem",
               "dynamodb:PartiQLInsert", "dynamodb:PartiQLUpdate", "dynamodb:PartiQLDelete"],
    "Resource": TABLE_ARN,
    "Condition": {"ArnNotEquals": {"aws:PrincipalArn": ROLE_ARN}}}]}
EXPECTED_TRUST = {"Version": "2012-10-17", "Statement": [{
    "Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole",
    "Condition": {"StringEquals": {"aws:SourceAccount": {"Ref": "AWS::AccountId"}}}}]}
EXPECTED_PATTERNS = {
    "ClusterArn": "^$|^arn:aws:ecs:us-east-1:[0-9]{12}:cluster/bakata-research-[A-Za-z0-9_-]{1,80}$",
    "WorkerTaskDefinitionArn": "^$|^arn:aws:ecs:us-east-1:[0-9]{12}:task-definition/bakata-research-[A-Za-z0-9_-]{1,80}-persistent-fixture:[1-9][0-9]*$",
    "ProxyTaskDefinitionArn": "^$|^arn:aws:ecs:us-east-1:[0-9]{12}:task-definition/bakata-research-[A-Za-z0-9_-]{1,80}-proxy-fixture:[1-9][0-9]*$",
    "WorkerTaskRoleArn": "^$|^arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_-]{1,64}$",
    "WorkerExecutionRoleArn": "^$|^arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_-]{1,64}$",
    "ProxyExecutionRoleArn": "^$|^arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_-]{1,64}$",
    "ProxyTaskRoleArn": "^$|^arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_-]{1,64}$",
    "CodeBucket": "^$|^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$",
    "CodeKey": "^$|^[A-Za-z0-9/_.-]{1,512}\\.zip$",
    "CodeVersion": "^$|^[A-Za-z0-9._-]{1,1024}$",
    "PairNonce": "^$|^[0-9a-f]{32}$",
    "FoundationStackName": "^$|^bakata-research-[A-Za-z0-9-]{1,80}$",
}
FLAG = {"Type": "String", "Default": "false", "AllowedValues": ["false", "true"]}
# Network is imported from foundation.json: below we check that each import is the export of its own
# role, that each export points at its own reviewed resource, and the exact worker-to-proxy ingress.
EXPECTED_ASSERTIONS = [{"Fn::Not": [{"Fn::Equals": [{"Ref": k}, ""]}]} for k in EXPECTED_PATTERNS]
NETWORK_IMPORTS = {"BAKATA_PROXY_SUBNET": "ProxyFixtureSubnet", "BAKATA_PROXY_SECURITY_GROUP": "ProxyFixtureSecurityGroup",
                   "BAKATA_WORKER_SUBNET": "ProxyFixtureWorkerSubnet",
                   "BAKATA_WORKER_SECURITY_GROUP": "ProxyFixtureWorkerSecurityGroup"}
EXPECTED_FUNCTION = {
    "FunctionName": {"Fn::Sub": "${AWS::StackName}-pair-controller"},
    "Runtime": "python3.12",
    "Architectures": ["x86_64"],
    "Handler": "intelligence.research_pair_handler.handler",
    "Role": {"Fn::GetAtt": ["ControllerRole", "Arn"]},
    "Code": {"S3Bucket": {"Ref": "CodeBucket"}, "S3Key": {"Ref": "CodeKey"}, "S3ObjectVersion": {"Ref": "CodeVersion"}},
    "Timeout": 120,
    "MemorySize": 128,
    "ReservedConcurrentExecutions": 1,
    "LoggingConfig": {"LogGroup": {"Ref": "ControllerLogs"}},
    "Environment": {"Variables": {
        "BAKATA_PAIR_CONTROLLER_ENABLED": "true",
        "BAKATA_PAIR_LAUNCH_ENABLED": {"Ref": "EnablePairLaunch"},
        "BAKATA_PAIR_TABLE": {"Ref": "PairLedger"},
        "BAKATA_PAIR_NONCE": {"Ref": "PairNonce"},
        "BAKATA_CLUSTER": {"Ref": "ClusterArn"},
        "BAKATA_PROXY_DEFINITION": {"Ref": "ProxyTaskDefinitionArn"},
        "BAKATA_WORKER_DEFINITION": {"Ref": "WorkerTaskDefinitionArn"},
        "BAKATA_PROXY_SUBNET": {"Fn::ImportValue": {"Fn::Sub": "${FoundationStackName}-" + NETWORK_IMPORTS["BAKATA_PROXY_SUBNET"]}},
        "BAKATA_PROXY_SECURITY_GROUP": {"Fn::ImportValue": {"Fn::Sub": "${FoundationStackName}-" + NETWORK_IMPORTS["BAKATA_PROXY_SECURITY_GROUP"]}},
        "BAKATA_WORKER_SUBNET": {"Fn::ImportValue": {"Fn::Sub": "${FoundationStackName}-" + NETWORK_IMPORTS["BAKATA_WORKER_SUBNET"]}},
        "BAKATA_WORKER_SECURITY_GROUP": {"Fn::ImportValue": {"Fn::Sub": "${FoundationStackName}-" + NETWORK_IMPORTS["BAKATA_WORKER_SECURITY_GROUP"]}},
    }},
}
# No schedule, event source, URL or invoke permission: only an operator can invoke.
ALLOWED_TYPES = {"PairLedger": "AWS::DynamoDB::Table", "ControllerLogs": "AWS::Logs::LogGroup",
                 "ControllerRole": "AWS::IAM::Role", "ControllerFunction": "AWS::Lambda::Function",
                 "ControllerInvokeConfig": "AWS::Lambda::EventInvokeConfig"}
# Lambda must never retry or replay an async invocation on its own (it could launch late).
EXPECTED_INVOKE_CONFIG = {"FunctionName": {"Ref": "ControllerFunction"}, "Qualifier": "$LATEST",
                          "MaximumRetryAttempts": 0, "MaximumEventAgeInSeconds": 60}
EXPECTED_REGION_RULE = {"RuleCondition": {"Fn::Equals": [{"Ref": "EnablePairController"}, "true"]},
                        "Assertions": [{"Assert": {"Fn::Equals": [{"Ref": "AWS::Region"}, "us-east-1"]},
                                        "AssertDescription": "Pair controller is reviewed for us-east-1 only"}]}


def violations(t):
    found = []
    params = t["Parameters"]
    if params.get("EnablePairController") != FLAG:
        found.append("enable flag changed")
    if params.get("EnablePairLaunch") != FLAG:
        found.append("launch flag changed")
    if t.get("Conditions") != {ON: {"Fn::Equals": [{"Ref": "EnablePairController"}, "true"]}}:
        found.append("condition changed")
    if set(params) != {"EnablePairController", "EnablePairLaunch", *EXPECTED_PATTERNS}:
        found.append("parameters changed")
    for key, pattern in EXPECTED_PATTERNS.items():
        if params.get(key, {}).get("AllowedPattern") != pattern or params[key].get("Default") != "":
            found.append("parameter pattern widened: " + key)
    rule = t.get("Rules", {}).get("ReviewedInputsWhenEnabled", {})
    if rule.get("RuleCondition") != {"Fn::Equals": [{"Ref": "EnablePairController"}, "true"]}:
        found.append("rule condition changed")
    required = [a.get("Assert") for a in rule.get("Assertions", [])]
    if required != EXPECTED_ASSERTIONS:
        found.append("inputs not all required when enabled")
    if t["Resources"].get("ControllerFunction", {}).get("Properties") != EXPECTED_FUNCTION:
        found.append("controller function changed")
    if t["Resources"].get("ControllerInvokeConfig", {}).get("Properties") != EXPECTED_INVOKE_CONFIG:
        found.append("async retries or event age changed")
    if t.get("Rules", {}).get("ReviewedRegion") != EXPECTED_REGION_RULE:
        found.append("region rule changed")

    resources = t["Resources"]
    if {k: v.get("Type") for k, v in resources.items()} != ALLOWED_TYPES:
        found.append("resource set changed")
    for name, res in resources.items():
        if res.get("Condition") != ON:
            found.append("unconditioned resource " + name)
    for name, out in t.get("Outputs", {}).items():
        if out.get("Condition") != ON:
            found.append("unconditioned output " + name)

    ledger = resources.get("PairLedger", {})
    props = ledger.get("Properties", {})
    if ledger.get("DeletionPolicy") != "Retain" or ledger.get("UpdateReplacePolicy") != "Retain":
        found.append("ledger can be deleted or replaced")
    if (props.get("DeletionProtectionEnabled") is not True
        or props.get("PointInTimeRecoverySpecification") != {"PointInTimeRecoveryEnabled": True}
        or props.get("SSESpecification") != {"SSEEnabled": True}
        or props.get("TableName") != {"Fn::Sub": "${AWS::StackName}-pair-ledger"}):
        found.append("ledger protection changed")
    if props.get("ResourcePolicy") != {"PolicyDocument": EXPECTED_LEDGER_POLICY}:
        found.append("ledger writable by principals other than the controller")

    role = resources.get("ControllerRole", {}).get("Properties", {})
    if set(role) != {"RoleName", "AssumeRolePolicyDocument", "Policies"}:
        found.append("controller role has extra properties (path, managed policies, boundary changes)")
    if role.get("RoleName") != {"Fn::Sub": "${AWS::StackName}-pair-controller"}:
        found.append("controller role name changed")
    if role.get("AssumeRolePolicyDocument") != EXPECTED_TRUST:
        found.append("controller trust changed")
    policies = role.get("Policies", [])
    if len(policies) != 1 or policies[0].get("PolicyName") != "PairControllerLeastPrivilege":
        found.append("controller policy set changed")
    else:
        statements = policies[0]["PolicyDocument"].get("Statement", [])
        actual = {s.get("Sid"): {k: v for k, v in s.items() if k != "Sid"} for s in statements}
        if len(actual) != len(statements) or actual != EXPECTED_STATEMENTS:
            for sid in sorted(set(actual) | set(EXPECTED_STATEMENTS), key=str):
                if actual.get(sid) != EXPECTED_STATEMENTS.get(sid):
                    found.append("controller statement changed: " + str(sid))
    return found


def network_violations(foundation, proxy):
    found = []
    res = foundation["Resources"]
    proxy_sg = ({"Ref": "ProxyFixtureSecurityGroup"}, {"Fn::GetAtt": ["ProxyFixtureSecurityGroup", "GroupId"]})
    ingress = [r["Properties"] for r in res.values() if r["Type"] == "AWS::EC2::SecurityGroupIngress"
               and r["Properties"].get("GroupId") in proxy_sg]
    if ingress != [{"GroupId": {"Ref": "ProxyFixtureSecurityGroup"},
                    "SourceSecurityGroupId": {"Ref": "ProxyFixtureWorkerSecurityGroup"},
                    "IpProtocol": "tcp", "FromPort": 8443, "ToPort": 8443}]:
        found.append("proxy ingress is not exactly worker SG on tcp/8443")
    sg = res["ProxyFixtureSecurityGroup"]["Properties"]
    if sg.get("SecurityGroupIngress"):
        found.append("inline proxy ingress")
    if sg.get("SecurityGroupEgress") != [
            {"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443, "DestinationSecurityGroupId": {"Ref": "EndpointSecurityGroup"}},
            {"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443, "DestinationPrefixListId": {"Ref": "S3ManagedPrefixList"}}]:
        found.append("proxy egress widened")
    if any(r["Type"] == "AWS::EC2::SecurityGroupEgress" and r["Properties"].get("GroupId") in proxy_sg
           for r in res.values()):
        found.append("separate proxy egress rule")
    proxy_task=proxy["Resources"]["ProxyTask"]["Properties"]
    package_role=proxy["Resources"].get("ProxyPackageRole",{}).get("Properties",{})
    if proxy_task.get("TaskRoleArn") != {"Fn::GetAtt":["ProxyPackageRole","Arn"]}:
        found.append("proxy task package-reader role is missing or unexpected")
    for name in ("ProxyExecutionRole","ProxyPackageRole"):
        trust=proxy["Resources"].get(name,{}).get("Properties",{}).get("AssumeRolePolicyDocument",{}).get("Statement",[])
        expected_trust=[{
            "Effect":"Allow",
            "Principal":{"Service":"ecs-tasks.amazonaws.com"},
            "Action":"sts:AssumeRole",
            "Condition":{
                "StringEquals":{"aws:SourceAccount":{"Ref":"AWS::AccountId"}},
                "ArnLike":{"aws:SourceArn":{"Fn::Sub":"arn:${AWS::Partition}:ecs:${AWS::Region}:${AWS::AccountId}:*"}},
            },
        }]
        if trust!=expected_trust:
            found.append(name+" trust lacks ECS confused-deputy conditions")
    package_statements=[
        s for policy in package_role.get("Policies",[])
        for s in policy.get("PolicyDocument",{}).get("Statement",[])
    ]
    expected_package_statements=[
        {
            "Sid":"ReadExactCurrentSyntheticPackage","Effect":"Allow",
            "Action":"secretsmanager:GetSecretValue","Resource":{"Ref":"ProxyPackageSecretArn"},
            "Condition":{
                "StringEquals":{
                    "secretsmanager:VersionId":{"Ref":"ProxyPackageVersionId"},
                    "secretsmanager:VersionStage":"AWSCURRENT",
                    "aws:ResourceAccount":{"Ref":"AWS::AccountId"},
                },
                "DateLessThan":{"aws:CurrentTime":{"Ref":"ProxyPackageExpiresAt"}},
            },
        },
        {
            "Sid":"DecryptOnlyThisSecretVersionThroughSecretsManager","Effect":"Allow",
            "Action":"kms:Decrypt","Resource":{"Ref":"ProxyPackageKmsKeyArn"},
            "Condition":{
                "StringEquals":{
                    "kms:ViaService":{"Fn::Sub":"secretsmanager.${AWS::Region}.amazonaws.com"},
                    "kms:CallerAccount":{"Ref":"AWS::AccountId"},
                    "kms:EncryptionContext:SecretARN":{"Ref":"ProxyPackageSecretArn"},
                    "kms:EncryptionContext:SecretVersionId":{"Ref":"ProxyPackageVersionId"},
                },
                "DateLessThan":{"aws:CurrentTime":{"Ref":"ProxyPackageExpiresAt"}},
            },
        },
    ]
    if package_statements!=expected_package_statements:
        found.append("proxy package-reader permissions are not exact and bounded")
    worker_package=foundation["Resources"].get("WorkerPackagePolicy",{})
    worker_props=worker_package.get("Properties",{})
    worker_statements=worker_props.get("PolicyDocument",{}).get("Statement",[])
    if (worker_package.get("Condition")!="WorkerPackageBindingEnabled"
        or worker_props.get("Roles") != [{"Ref":"FixtureTaskRole"}]
        or len(worker_statements)!=2
        or worker_statements[0].get("Action")!="secretsmanager:GetSecretValue"
        or worker_statements[0].get("Resource")!={"Ref":"WorkerPackageSecretArn"}
        or worker_statements[0].get("Condition",{}).get("StringEquals",{}).get("secretsmanager:VersionId")!={"Ref":"WorkerPackageVersionId"}
        or worker_statements[0].get("Condition",{}).get("StringEquals",{}).get("secretsmanager:VersionStage")!="AWSCURRENT"
        or worker_statements[1].get("Action")!="kms:Decrypt"
        or worker_statements[1].get("Resource")!={"Ref":"WorkerPackageKmsKeyArn"}
        or worker_statements[1].get("Condition",{}).get("StringEquals",{}).get("kms:EncryptionContext:SecretARN")!={"Ref":"WorkerPackageSecretArn"}
        or worker_statements[1].get("Condition",{}).get("StringEquals",{}).get("kms:EncryptionContext:SecretVersionId")!={"Ref":"WorkerPackageVersionId"}):
        found.append("worker package policy is not opt-in and bound to its exact secret version")
    worker_statements = [s for p in res["FixtureTaskRole"]["Properties"]["Policies"]
                         for s in p["PolicyDocument"]["Statement"]]
    worker_actions = {a for s in worker_statements
                      for a in ([s.get("Action")] if isinstance(s.get("Action"), str) else s.get("Action") or ["*"])}
    if (any(a.startswith(("ecs:", "iam:", "lambda:", "sts:")) or "*" in a for a in worker_actions)
        or any("NotAction" in s or "NotResource" in s for s in worker_statements)):
        found.append("worker task role can control tasks or roles")
    if worker_actions & {"secretsmanager:GetSecretValue", "kms:Decrypt"}:
        found.append("persistent worker task role has unreviewed package-secret access")
    if any(s.get("Effect") == "Allow" and s.get("Resource") in ("*", ["*"]) for s in worker_statements):
        found.append("worker task role has a wildcard resource")
    if res["FixtureTaskRole"]["Properties"].get("ManagedPolicyArns"):
        found.append("worker task role has managed policies")
    return found


def import_violations(template, foundation):
    """Every network value the controller uses must be foundation's reviewed export for that role."""
    found = []
    env = template["Resources"]["ControllerFunction"]["Properties"]["Environment"]["Variables"]
    outputs = foundation["Outputs"]
    for var, export in NETWORK_IMPORTS.items():
        if env.get(var) != {"Fn::ImportValue": {"Fn::Sub": "${FoundationStackName}-" + export}}:
            found.append("network value not imported from foundation: " + var)
        output = outputs.get(export, {})
        if (output.get("Value") != {"Ref": export} or output.get("Condition") != "ProxyFixtureEnabled"
                or output.get("Export") != {"Name": {"Fn::Sub": "${AWS::StackName}-" + export}}):
            found.append("foundation does not export reviewed " + export)
    return found


def _stmt(t, sid):
    return next(s for s in t["Resources"]["ControllerRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
                if s.get("Sid") == sid)


# Includes the 24 mutations of the independent audit (21 previously undetected).
TEMPLATE_MUTATIONS = {
    "enabled by default": lambda t: t["Parameters"]["EnablePairController"].update(Default="true"),
    "unconditioned resource": lambda t: t["Resources"]["ControllerRole"].pop("Condition"),
    "runnable resource": lambda t: t["Resources"].update(F={"Type": "AWS::Lambda::Function", "Condition": ON}),
    "extra inline role policy resource": lambda t: t["Resources"].update(P={"Type": "AWS::IAM::RolePolicy", "Condition": ON, "Properties": {
        "RoleName": {"Ref": "ControllerRole"}, "PolicyName": "x",
        "PolicyDocument": {"Statement": [{"Effect": "Allow", "Action": "*", "Resource": "*"}]}}}),
    "input not required": lambda t: t["Rules"]["ReviewedInputsWhenEnabled"]["Assertions"].pop(),
    "rule never applies": lambda t: t["Rules"]["ReviewedInputsWhenEnabled"].update(RuleCondition={"Fn::Equals": ["a", "b"]}),
    "pattern widened": lambda t: t["Parameters"]["WorkerTaskRoleArn"].update(AllowedPattern=".*"),
    "ledger writable": lambda t: t["Resources"]["PairLedger"]["Properties"].pop("ResourcePolicy"),
    "ledger deny weakened by AND": lambda t: t["Resources"]["PairLedger"]["Properties"]["ResourcePolicy"]["PolicyDocument"]["Statement"][0]["Condition"].update(
        ArnNotLike={"aws:PrincipalArn": "arn:aws:iam::*:role/*"}),
    "ledger deny missing UpdateItem": lambda t: t["Resources"]["PairLedger"]["Properties"]["ResourcePolicy"]["PolicyDocument"]["Statement"][0]["Action"].remove("dynamodb:UpdateItem"),
    "ledger deletable": lambda t: t["Resources"]["PairLedger"].update(DeletionPolicy="Delete"),
    "ledger replaceable": lambda t: t["Resources"]["PairLedger"].update(UpdateReplacePolicy="Delete"),
    "exec deny removed": lambda t: t["Resources"]["ControllerRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"].remove(_stmt(t, "NeverExecuteCommand")),
    "RunTask wildcard": lambda t: _stmt(t, "RunOnlyReviewedDefinitions").update(Resource="*"),
    "RunTask wildcard list": lambda t: _stmt(t, "RunOnlyReviewedDefinitions").update(Resource=["*"]),
    "RunTask any ARN": lambda t: _stmt(t, "RunOnlyReviewedDefinitions").update(Resource="arn:aws:ecs:*:*:*"),
    "RunTask without cluster": lambda t: _stmt(t, "RunOnlyReviewedDefinitions")["Condition"].pop("ArnEquals"),
    "RunTask without request tag": lambda t: _stmt(t, "RunOnlyReviewedDefinitions")["Condition"].pop("StringEquals"),
    "RunTask any tag keys": lambda t: _stmt(t, "RunOnlyReviewedDefinitions")["Condition"].pop("ForAllValues:StringEquals"),
    "unexpected action": lambda t: _stmt(t, "ObserveAndStopResearchTasks")["Action"].append("ecs:RegisterTaskDefinition"),
    "wildcard action": lambda t: _stmt(t, "ListOnlyResearchCluster").update(Action="ecs:*"),
    "StopTask without tag": lambda t: _stmt(t, "ObserveAndStopResearchTasks")["Condition"].pop("StringEquals"),
    "split Describe without tag": lambda t: t["Resources"]["ControllerRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"].append(
        {"Sid": "Extra", "Effect": "Allow", "Action": "ecs:DescribeTasks", "Resource": "*"}),
    "PassRole without service": lambda t: _stmt(t, "PassOnlyReviewedTaskRoles").pop("Condition"),
    "PassRole wildcard": lambda t: _stmt(t, "PassOnlyReviewedTaskRoles").update(Resource="*"),
    "PassRole extra admin role": lambda t: _stmt(t, "PassOnlyReviewedTaskRoles")["Resource"].append("arn:aws:iam::123456789012:role/Admin"),
    "controller deletes items": lambda t: _stmt(t, "AppendOnlyPairLedger")["Action"].append("dynamodb:DeleteItem"),
    "ledger any partition": lambda t: _stmt(t, "AppendOnlyPairLedger")["Condition"]["ForAllValues:StringLike"].update({"dynamodb:LeadingKeys": ["*"]}),
    "ledger without Null guard": lambda t: _stmt(t, "AppendOnlyPairLedger")["Condition"].pop("Null"),
    "trust without account": lambda t: t["Resources"]["ControllerRole"]["Properties"]["AssumeRolePolicyDocument"]["Statement"][0].pop("Condition"),
    "trust other account": lambda t: t["Resources"]["ControllerRole"]["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]["Condition"]["StringEquals"].update(
        {"aws:SourceAccount": "999999999999"}),
    "managed policy": lambda t: t["Resources"]["ControllerRole"]["Properties"].update(ManagedPolicyArns=["arn:aws:iam::aws:policy/AdministratorAccess"]),
    "role path breaks ledger ARN": lambda t: t["Resources"]["ControllerRole"]["Properties"].update(Path="/x/"),
    "logs any group": lambda t: _stmt(t, "OwnLogsOnly").update(Resource="*"),
    "launch hard-enabled": lambda t: t["Resources"]["ControllerFunction"]["Properties"]["Environment"]["Variables"].update(
        BAKATA_PAIR_LAUNCH_ENABLED="true"),
    "launch flag default true": lambda t: t["Parameters"]["EnablePairLaunch"].update(Default="true"),
    "unpinned code version": lambda t: t["Resources"]["ControllerFunction"]["Properties"]["Code"].pop("S3ObjectVersion"),
    "parallel invocations": lambda t: t["Resources"]["ControllerFunction"]["Properties"].pop("ReservedConcurrentExecutions"),
    "other execution role": lambda t: t["Resources"]["ControllerFunction"]["Properties"].update(
        Role="arn:aws:iam::123456789012:role/Admin"),
    "env from extra variable": lambda t: t["Resources"]["ControllerFunction"]["Properties"]["Environment"]["Variables"].update(
        AWS_ENDPOINT_URL="http://evil"),
    "schedule added": lambda t: t["Resources"].update(S={"Type": "AWS::Events::Rule", "Condition": ON}),
    "public invoke permission": lambda t: t["Resources"].update(P2={"Type": "AWS::Lambda::Permission", "Condition": ON}),
    "function URL": lambda t: t["Resources"].update(U={"Type": "AWS::Lambda::Url", "Condition": ON}),
    "foundation stack not required": lambda t: t["Rules"]["ReviewedInputsWhenEnabled"]["Assertions"].pop(),
    "any stack may supply the network": lambda t: t["Parameters"]["FoundationStackName"].update(
        AllowedPattern="^$|^[A-Za-z][A-Za-z0-9-]{0,127}$"),
    "free network parameter reintroduced": lambda t: t["Parameters"].update(
        WorkerSubnet={"Type": "String", "Default": ""}),
    "nonce pattern widened": lambda t: t["Parameters"]["PairNonce"].update(AllowedPattern=".*"),
    "async retries default": lambda t: t["Resources"].pop("ControllerInvokeConfig"),
    "async retries enabled": lambda t: t["Resources"]["ControllerInvokeConfig"]["Properties"].update(MaximumRetryAttempts=2),
    "stale events replayed": lambda t: t["Resources"]["ControllerInvokeConfig"]["Properties"].update(MaximumEventAgeInSeconds=21600),
    "any region": lambda t: t["Rules"].pop("ReviewedRegion"),
    "short timeout": lambda t: t["Resources"]["ControllerFunction"]["Properties"].update(Timeout=10),
}


class PairControllerIamTests(unittest.TestCase):
    def test_template_invariants(self):
        self.assertEqual(violations(TEMPLATE), [])

    def test_cross_template_separation(self):
        self.assertEqual(network_violations(FOUNDATION, PROXY), [])
        self.assertEqual(import_violations(TEMPLATE, FOUNDATION), [])

    def test_import_mutations_detected(self):
        def env(t):
            return t["Resources"]["ControllerFunction"]["Properties"]["Environment"]["Variables"]
        swapped = copy.deepcopy(TEMPLATE)
        env(swapped)["BAKATA_PROXY_SUBNET"], env(swapped)["BAKATA_WORKER_SUBNET"] = (
            env(swapped)["BAKATA_WORKER_SUBNET"], env(swapped)["BAKATA_PROXY_SUBNET"])
        literal = copy.deepcopy(TEMPLATE)
        env(literal)["BAKATA_WORKER_SECURITY_GROUP"] = "sg-" + "f" * 17
        other_stack = copy.deepcopy(TEMPLATE)
        env(other_stack)["BAKATA_PROXY_SECURITY_GROUP"] = {"Fn::ImportValue": "shared-sg"}
        for name, t in {"proxy/worker swapped": swapped, "literal SG": literal, "foreign export": other_stack}.items():
            with self.subTest(name):
                self.assertTrue(import_violations(t, FOUNDATION), name)
                self.assertTrue(violations(t), name)  # the exact function comparison also catches it
        unexported = copy.deepcopy(FOUNDATION)
        unexported["Outputs"]["ProxyFixtureSecurityGroup"].pop("Export")
        renamed = copy.deepcopy(FOUNDATION)
        renamed["Outputs"]["ProxyFixtureWorkerSubnet"]["Value"] = {"Ref": "ResearchSubnet"}
        for name, f in {"export removed": unexported, "export points elsewhere": renamed}.items():
            with self.subTest(name):
                self.assertTrue(import_violations(TEMPLATE, f), name)

    def test_template_mutations_detected(self):
        for name, fn in TEMPLATE_MUTATIONS.items():
            t = copy.deepcopy(TEMPLATE)
            fn(t)
            with self.subTest(name):
                self.assertNotEqual(violations(t), [], name)

    def test_network_mutations_detected(self):
        def foundation(fn):
            f = copy.deepcopy(FOUNDATION)
            fn(f["Resources"])
            return f
        cases = {
            "ingress from endpoints": foundation(lambda r: r["ProxyFixtureIngress"]["Properties"].update(
                SourceSecurityGroupId={"Ref": "EndpointSecurityGroup"})),
            "ingress port widened": foundation(lambda r: r["ProxyFixtureIngress"]["Properties"].update(ToPort=9000)),
            "extra ingress via GetAtt": foundation(lambda r: r.update(X={"Type": "AWS::EC2::SecurityGroupIngress", "Properties": {
                "GroupId": {"Fn::GetAtt": ["ProxyFixtureSecurityGroup", "GroupId"]}, "CidrIp": "0.0.0.0/0",
                "IpProtocol": "-1"}})),
            "proxy egress opened": foundation(lambda r: r["ProxyFixtureSecurityGroup"]["Properties"]["SecurityGroupEgress"].append(
                {"IpProtocol": "-1", "CidrIp": "0.0.0.0/0"})),
            "worker role wildcard write": foundation(lambda r: r["FixtureTaskRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"].append(
                {"Effect": "Allow", "Action": "dynamodb:PutItem", "Resource": "*"})),
            "worker role NotAction": foundation(lambda r: r["FixtureTaskRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"].append(
                {"Effect": "Allow", "NotAction": "s3:GetObject", "Resource": "arn:aws:s3:::x/*"})),
            "worker role controls tasks": foundation(lambda r: r["FixtureTaskRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"].append(
                {"Effect": "Allow", "Action": "ecs:RunTask", "Resource": "*"})),
            "worker role reads package secret": foundation(lambda r: r["FixtureTaskRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"].append(
                {"Effect": "Allow", "Action": ["secretsmanager:GetSecretValue", "kms:Decrypt"], "Resource": "*"})),
            "worker package policy reads proxy secret": foundation(lambda r: r["WorkerPackagePolicy"]["Properties"]["PolicyDocument"]["Statement"][0].update(
                Resource={"Ref":"ProxyPackageSecretArn"})),
        }
        for name, f in cases.items():
            with self.subTest(name):
                self.assertTrue(network_violations(f, PROXY), name)
        p = copy.deepcopy(PROXY)
        p["Resources"]["ProxyTask"]["Properties"]["TaskRoleArn"] = "arn:aws:iam::123456789012:role/x"
        self.assertTrue(network_violations(FOUNDATION, p))


if __name__ == "__main__":
    unittest.main()

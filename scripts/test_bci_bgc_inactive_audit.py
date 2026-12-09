import json
from pathlib import Path
import unittest

TEMPLATE = Path(__file__).resolve().parents[1] / "infra/github-control/inactive-audit-template.json"

class InactiveAuditTests(unittest.TestCase):
    def setUp(self):
        self.resources = json.loads(TEMPLATE.read_text(encoding="utf-8"))["Resources"]

    def test_exact_resources_and_no_secret_permission(self):
        self.assertEqual(set(self.resources), {"AuditLog", "AuditRole", "AuditFunction",
                                               "AuditVersion", "AuditAlias", "UnattachedCallerPolicy"})
        role = self.resources["AuditRole"]["Properties"]
        self.assertEqual(role["AssumeRolePolicyDocument"]["Statement"],
                         [{"Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"},
                           "Action": "sts:AssumeRole"}])
        self.assertNotIn("ManagedPolicyArns", role)
        self.assertEqual(len(role["Policies"]), 1)
        statement = role["Policies"][0]["PolicyDocument"]["Statement"]
        self.assertEqual(len(statement), 1)
        self.assertEqual(set(statement[0]["Action"]), {"logs:CreateLogStream", "logs:PutLogEvents"})
        self.assertEqual(statement[0]["Resource"]["Fn::Sub"],
                         "arn:${AWS::Partition}:logs:${AWS::Region}:${AWS::AccountId}:log-group:/aws/lambda/bakata-github-control-audit:log-stream:*")
        policy = self.resources["UnattachedCallerPolicy"]["Properties"]
        self.assertTrue(set(policy) <= {"Description", "PolicyDocument"})
        self.assertEqual(policy["PolicyDocument"]["Statement"],
                         [{"Effect": "Allow", "Action": "lambda:InvokeFunction",
                           "Resource": {"Ref": "AuditAlias"}}])

    def test_health_and_unknown_operations(self):
        props = self.resources["AuditFunction"]["Properties"]
        self.assertNotIn("Environment", props)
        self.assertNotIn("ReservedConcurrentExecutions", props)
        namespace = {}
        exec(compile(props["Code"]["ZipFile"], "inline_handler.py", "exec"), namespace)
        handler = namespace["handler"]
        self.assertEqual(handler({"operation": "health"}, None)["status"], "inactive")
        for event in (None, [], {}, {"operation": "repository.audit"},
                      {"operation": "apply"}, {"operation": "health", "key": "sentinel"},
                      {"operation": ["health"]}):
            self.assertEqual(handler(event, None),
                             {"status": "blocked", "reason": "bootstrap-health-only"})

if __name__ == "__main__":
    unittest.main()

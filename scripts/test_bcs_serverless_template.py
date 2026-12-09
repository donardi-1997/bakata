#!/usr/bin/env python3
"""Contracts for the inactive BCS serverless plane.

Asserts that a default deployment creates nothing, that every resource is
gated, that only justified services are present, that IAM is least privilege
and that no secret is embedded in the template.
"""
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "infra" / "bcs" / "serverless.yaml"

JUSTIFIED_TYPES = {
    "AWS::SQS::Queue",
    "AWS::DynamoDB::Table",
    "AWS::Logs::LogGroup",
    "AWS::IAM::Role",
    "AWS::Lambda::Function",
    "AWS::Lambda::EventSourceMapping",
    "AWS::CloudWatch::Alarm",
}


class CfnLoader(yaml.SafeLoader):
    pass


def _cfn(loader, tag_suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node)
    else:
        value = loader.construct_mapping(node)
    return {tag_suffix: value}


CfnLoader.add_multi_constructor("!", _cfn)


class ServerlessTemplateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.raw = TEMPLATE.read_text(encoding="utf-8")
        cls.doc = yaml.load(cls.raw, Loader=CfnLoader)

    def test_activation_defaults_to_false_and_gates_everything(self) -> None:
        activation = self.doc["Parameters"]["Activation"]
        self.assertEqual(activation["Default"], "false")
        self.assertEqual(activation["AllowedValues"], ["true", "false"])
        self.assertIn("IsActive", self.doc["Conditions"])
        resources = self.doc["Resources"]
        self.assertGreater(len(resources), 0)
        for name, resource in resources.items():
            self.assertEqual(resource.get("Condition"), "IsActive", f"{name} is not gated")
        for name, output in self.doc.get("Outputs", {}).items():
            self.assertEqual(output.get("Condition"), "IsActive", f"output {name} is not gated")

    def test_default_deployment_creates_zero_resources(self) -> None:
        active = self.doc["Parameters"]["Activation"]["Default"] == "true"
        created = [n for n, r in self.doc["Resources"].items() if active or r.get("Condition") != "IsActive"]
        self.assertEqual(created, [])

    def test_only_justified_services(self) -> None:
        types = {r["Type"] for r in self.doc["Resources"].values()}
        self.assertEqual(types - JUSTIFIED_TYPES, set())
        for excluded in ("AWS::ApiGatewayV2::Api", "AWS::Events::Rule", "AWS::SecretsManager::Secret",
                         "AWS::SNS::Topic", "AWS::IAM::User", "AWS::S3::Bucket"):
            self.assertNotIn(excluded, types)

    def test_no_embedded_secrets_or_access_keys(self) -> None:
        patterns = [r"AKIA[0-9A-Z]{16}", r"wJalrXUtnFEMI", r"BEGIN (RSA |EC )?PRIVATE KEY",
                    r"(?i)password\s*[:=]\s*\S+", r"(?i)secret\s*[:=]\s*\S+"]
        for pattern in patterns:
            self.assertIsNone(re.search(pattern, self.raw), f"template matches {pattern}")
        self.assertNotIn("AWS::IAM::AccessKey", {r["Type"] for r in self.doc["Resources"].values()})

    def test_iam_is_least_privilege(self) -> None:
        roles = [r for r in self.doc["Resources"].values() if r["Type"] == "AWS::IAM::Role"]
        self.assertEqual(len(roles), 1)
        statements = roles[0]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        self.assertTrue(statements)
        forbidden_prefixes = ("iam:", "s3:", "sts:AssumeRoleWith", "dynamodb:Scan", "sqs:PurgeQueue")
        for statement in statements:
            actions = statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]]
            self.assertNotIn("*", actions)
            for action in actions:
                self.assertFalse(action.startswith(forbidden_prefixes), action)
            self.assertNotEqual(statement["Resource"], "*")
        assume = roles[0]["Properties"]["AssumeRolePolicyDocument"]["Statement"]
        self.assertEqual(assume[0]["Principal"], {"Service": "lambda.amazonaws.com"})
        self.assertEqual(assume[0]["Action"], "sts:AssumeRole")

    def test_queues_are_encrypted_and_have_a_bounded_dead_letter(self) -> None:
        queues = {n: r["Properties"] for n, r in self.doc["Resources"].items() if r["Type"] == "AWS::SQS::Queue"}
        self.assertEqual(set(queues), {"InboxQueue", "DeadLetterQueue"})
        for props in queues.values():
            self.assertTrue(props["SqsManagedSseEnabled"])
        redrive = queues["InboxQueue"]["RedrivePolicy"]
        self.assertLessEqual(redrive["maxReceiveCount"], 5)
        self.assertIn("DeadLetterQueue", str(redrive["deadLetterTargetArn"]))

    def test_idempotency_table_is_bounded_and_protected(self) -> None:
        tables = [r["Properties"] for r in self.doc["Resources"].values() if r["Type"] == "AWS::DynamoDB::Table"]
        self.assertEqual(len(tables), 1)
        table = tables[0]
        self.assertEqual(table["BillingMode"], "PAY_PER_REQUEST")
        self.assertTrue(table["SSESpecification"]["SSEEnabled"])
        self.assertTrue(table["PointInTimeRecoverySpecification"]["PointInTimeRecoveryEnabled"])
        self.assertEqual(table["TimeToLiveSpecification"]["AttributeName"], "expires_at")
        self.assertTrue(table["TimeToLiveSpecification"]["Enabled"])

    def test_worker_is_bounded_and_commercially_disabled(self) -> None:
        functions = [r["Properties"] for r in self.doc["Resources"].values() if r["Type"] == "AWS::Lambda::Function"]
        self.assertEqual(len(functions), 1)
        function = functions[0]
        self.assertEqual(function["Runtime"], "provided.al2023")
        self.assertLessEqual(function["Timeout"], 30)
        self.assertLessEqual(function["MemorySize"], 1024)
        self.assertLessEqual(function["ReservedConcurrentExecutions"], 5)
        env = function["Environment"]["Variables"]
        self.assertEqual(env["BCS_AI_ENABLED"], "false")
        self.assertEqual(env["BCS_LIVE_SEND"], "false")
        for key in env:
            self.assertNotRegex(key, r"(?i)secret|token|password|api_key")

    def test_event_source_is_bounded_and_reports_failures(self) -> None:
        mappings = [r["Properties"] for r in self.doc["Resources"].values() if r["Type"] == "AWS::Lambda::EventSourceMapping"]
        self.assertEqual(len(mappings), 1)
        mapping = mappings[0]
        self.assertLessEqual(mapping["BatchSize"], 10)
        self.assertIn("ReportBatchItemFailures", mapping["FunctionResponseTypes"])
        self.assertLessEqual(mapping["ScalingConfig"]["MaximumConcurrency"], 5)

    def test_alarm_uses_an_existing_topic_only(self) -> None:
        alarms = [r["Properties"] for r in self.doc["Resources"].values() if r["Type"] == "AWS::CloudWatch::Alarm"]
        self.assertEqual(len(alarms), 1)
        self.assertEqual(alarms[0]["Threshold"], 1)
        self.assertEqual(alarms[0]["TreatMissingData"], "notBreaching")
        self.assertIn("If", alarms[0]["AlarmActions"])

    def test_artifact_parameters_are_empty_by_default(self) -> None:
        for name in ("LambdaCodeS3Bucket", "LambdaCodeS3Key", "LambdaCodeS3ObjectVersion"):
            self.assertEqual(self.doc["Parameters"][name]["Default"], "")
        self.assertIn("ActivationRequiresArtifact", self.doc["Rules"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

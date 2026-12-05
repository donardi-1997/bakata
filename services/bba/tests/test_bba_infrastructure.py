from pathlib import Path
import unittest


REPOSITORY = Path(__file__).resolve().parents[3]
RUNTIME_TEMPLATE = REPOSITORY / "infra" / "bba" / "runtime.yaml"
MEMORY_MODULE = REPOSITORY / "services" / "bba" / "bba_runtime" / "memory.py"
WRAPPER = REPOSITORY / "scripts" / "bba-qa-deploy.sh"
RUNTIME_ARN = (
    "arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:"
    "function:bakata-bba-qa-runtime"
)


class RuntimeTemplateTests(unittest.TestCase):
    def test_downstream_resources_use_stable_runtime_arn(self):
        template = RUNTIME_TEMPLATE.read_text(encoding="utf-8")
        self.assertIn(f"Resource: !Sub '{RUNTIME_ARN}'", template)
        self.assertIn(f"- RuntimeArn: !Sub '{RUNTIME_ARN}'", template)
        # Keep GetAtt only for the public stack output, not as a dependency of
        # the IAM role or Step Functions definition during code-only releases.
        self.assertEqual(template.count("!GetAtt BbaRuntimeFunction.Arn"), 1)

    def test_daily_qa_schedule_is_scoped_report_only_and_bounded(self):
        template = RUNTIME_TEMPLATE.read_text(encoding="utf-8")
        memory = MEMORY_MODULE.read_text(encoding="utf-8")
        # Account concurrency is at the minimum unreserved quota (10), so a
        # reserved Lambda slot is invalid. DynamoDB's conditional lease is the
        # authoritative single-run gate before any Bedrock request.
        self.assertNotIn("ReservedConcurrentExecutions:", template)
        self.assertIn('"sk": "LOCK#GLOBAL"', memory)
        self.assertIn(
            "ConditionExpression=\"attribute_not_exists(pk) OR expires_at < :now\"",
            memory,
        )
        self.assertIn("aws:SourceAccount: !Ref AWS::AccountId", template)
        self.assertIn(
            "aws:SourceArn: !Sub 'arn:${AWS::Partition}:scheduler:${AWS::Region}:${AWS::AccountId}:schedule/default/bakata-bba-qa-daily'",
            template,
        )
        schedule = template.split("  BbaDailySchedule:\n", 1)[1].split(
            "\n  BbaScheduleTargetErrorAlarm:", 1
        )[0]
        self.assertIn("State: DISABLED", schedule)
        self.assertNotIn("State: ENABLED", schedule)
        self.assertIn("MaximumRetryAttempts: 0", template)
        self.assertIn("BbaScheduleTargetErrorAlarm:", template)
        self.assertIn("BbaScheduleDroppedInvocationAlarm:", template)
        self.assertNotIn("\n      Tags:", schedule)
        self.assertIn(
            "Daily QA-only recommendations remain disabled until operational gates pass; human review and commercial writes remain disabled.",
            template,
        )

    def test_dashboard_s3_import_is_pinned_to_existing_bba_result_scope(self):
        wrapper = WRAPPER.read_text(encoding="utf-8")
        self.assertIn("readonly AWS_ACCOUNT='765761474007'", wrapper)
        self.assertIn(
            "readonly BBA_DATA_BUCKET='bakata-bba-qa-data-765761474007-us-east-1'",
            wrapper,
        )
        self.assertIn('object_key="runs/qa/${run_id}/result.json"', wrapper)
        self.assertIn("--version-id \"$version_id\"", wrapper)
        self.assertIn('--expected-bucket-owner "$AWS_ACCOUNT"', wrapper)
        self.assertIn('[[ "$version_readback" == "$version_id" ]]', wrapper)
        self.assertIn("import-s3)", wrapper)
        self.assertIn("validate_report_in_live_container", wrapper)
        self.assertIn("head-object", wrapper)
        self.assertIn("--expected-bucket-owner \"$AWS_ACCOUNT\"", wrapper)
        self.assertIn('metadata.get("ServerSideEncryption") != "AES256"', wrapper)
        self.assertIn('custom.get("result-schema") != "bakata-bba-run-result-v1"', wrapper)
        self.assertIn("dashboard-import.json", wrapper)
        self.assertIn("s3-source.json", wrapper)
        self.assertIn("BBA_QA_S3_REPORT_IMPORT_OK", wrapper)
        self.assertIn("State: DISABLED", RUNTIME_TEMPLATE.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

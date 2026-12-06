from contextlib import redirect_stdout
import io
import json
import sys
import tempfile
import types
from pathlib import Path
import unittest
from unittest.mock import patch


REPOSITORY = Path(__file__).resolve().parents[3]
RUNTIME_TEMPLATE = REPOSITORY / "infra" / "bba" / "runtime.yaml"
IMPORT_ACCESS_TEMPLATE = REPOSITORY / "infra" / "bba" / "qa-dashboard-import-access.json"
MEMORY_MODULE = REPOSITORY / "services" / "bba" / "bba_runtime" / "memory.py"
WRAPPER = REPOSITORY / "scripts" / "bba-qa-deploy.sh"
S3_IMPORT_ROUTE = WRAPPER.read_text(encoding="utf-8").split(
    "\nimport_s3_result() {", 1
)[1].split("\nrollback() {", 1)[0]
_python_start = S3_IMPORT_ROUTE.index("<<'PY'\n") + len("<<'PY'\n")
S3_IMPORT_PYTHON = S3_IMPORT_ROUTE[_python_start:S3_IMPORT_ROUTE.index(
    "\nPY\n", _python_start
)]
S3_BUCKET = "bakata-bba-qa-data-765761474007-us-east-1"
S3_KEY = "runs/qa/test-run/result.json"
S3_VERSION = "version-123"
AWS_ACCOUNT = "765761474007"
INPUT_DIGEST = "a" * 64
MAX_S3_BODY_BYTES = 131072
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
        self.assertIn("import-s3)", wrapper)
        self.assertIn("validate_report_in_live_container", wrapper)
        self.assertIn("python3 -c 'import boto3'", S3_IMPORT_ROUTE)
        self.assertNotIn("command -v aws", S3_IMPORT_ROUTE)
        self.assertNotIn("aws s3api", S3_IMPORT_ROUTE)
        self.assertIn('session.client("sts")', S3_IMPORT_PYTHON)
        self.assertIn('session.client("s3")', S3_IMPORT_PYTHON)
        self.assertIn('metadata.get("VersionId") != version_id', S3_IMPORT_PYTHON)
        self.assertIn('"ExpectedBucketOwner": expected_owner', S3_IMPORT_PYTHON)
        self.assertIn('"VersionId": version_id', S3_IMPORT_PYTHON)
        self.assertIn("1 <= size <= max_bytes", S3_IMPORT_PYTHON)
        self.assertIn('metadata.get("ContentType") != "application/json"', S3_IMPORT_PYTHON)
        self.assertIn('metadata.get("ServerSideEncryption") != "AES256"', S3_IMPORT_PYTHON)
        self.assertIn('custom.get("result-schema") != "bakata-bba-run-result-v1"', S3_IMPORT_PYTHON)
        self.assertIn('custom.get("input-sha256")', S3_IMPORT_PYTHON)
        self.assertIn("total > max_bytes", S3_IMPORT_PYTHON)
        self.assertIn("O_EXCL", S3_IMPORT_PYTHON)
        self.assertIn("0o600", S3_IMPORT_PYTHON)
        self.assertIn('report.get("input_digest") != input_digest', wrapper)
        self.assertIn("dashboard-import.json", wrapper)
        self.assertIn("s3-source.json", wrapper)
        self.assertIn("BBA_QA_S3_REPORT_IMPORT_OK", wrapper)
        self.assertIn("State: DISABLED", RUNTIME_TEMPLATE.read_text(encoding="utf-8"))


class BotoS3ImportTests(unittest.TestCase):
    def _metadata(self, body, changes=None):
        metadata = {
            "VersionId": S3_VERSION,
            "ContentLength": len(body),
            "ContentType": "application/json",
            "ServerSideEncryption": "AES256",
            "Metadata": {
                "result-schema": "bakata-bba-run-result-v1",
                "input-sha256": INPUT_DIGEST,
            },
        }
        if changes:
            metadata.update(changes)
        return metadata

    def _execute_import(
        self,
        destination,
        *,
        account=AWS_ACCOUNT,
        caller_arn=None,
        body_bytes=b"{}",
        head_changes=None,
        get_changes=None,
        trace=None,
    ):
        stream = io.BytesIO(body_bytes)
        head = self._metadata(body_bytes, head_changes)
        get = self._metadata(body_bytes, get_changes)

        class FakeS3:
            def __init__(self):
                self.head_calls = []
                self.get_calls = []

            def head_object(self, **kwargs):
                self.head_calls.append(kwargs)
                return dict(head)

            def get_object(self, **kwargs):
                self.get_calls.append(kwargs)
                return {**get, "Body": stream}

        class FakeSession:
            def __init__(self):
                self.services = []

            def client(self, service):
                self.services.append(service)
                if service == "sts":
                    return types.SimpleNamespace(
                        get_caller_identity=lambda: {
                            "Account": account,
                            "Arn": caller_arn
                            or f"arn:aws:sts::{AWS_ACCOUNT}:assumed-role/BakataQaSSMRole/qa-test",
                        }
                    )
                if service == "s3":
                    return s3
                raise AssertionError(f"unexpected boto3 client: {service}")

        s3 = FakeS3()
        session = FakeSession()
        boto3_mock = types.SimpleNamespace(
            Session=lambda **kwargs: (
                trace.update({"region": kwargs.get("region_name")})
                if trace is not None
                else None
            ) or session
        )
        if trace is not None:
            trace.update({"s3": s3, "body": stream, "session": session})

        output = io.StringIO()
        with patch.dict(sys.modules, {"boto3": boto3_mock}):
            with patch.object(
                sys,
                "argv",
                [
                    "bba-s3-import",
                    S3_BUCKET,
                    S3_KEY,
                    S3_VERSION,
                    str(destination),
                    AWS_ACCOUNT,
                ],
            ):
                with redirect_stdout(output):
                    exec(compile(S3_IMPORT_PYTHON, "bba-s3-import", "exec"), {})
        return output.getvalue(), s3, session, stream

    def test_uses_exact_identity_bucket_key_owner_and_version_for_head_and_get(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "report.json"
            output, s3, session, body = self._execute_import(destination)

            expected_request = {
                "Bucket": S3_BUCKET,
                "Key": S3_KEY,
                "VersionId": S3_VERSION,
                "ExpectedBucketOwner": AWS_ACCOUNT,
            }
            self.assertEqual(output.strip(), INPUT_DIGEST)
            self.assertEqual(destination.read_bytes(), b"{}")
            self.assertEqual(s3.head_calls, [expected_request])
            self.assertEqual(s3.get_calls, [expected_request])
            self.assertEqual(session.services, ["sts", "s3"])
            self.assertTrue(body.closed)

    def test_rejects_wrong_sts_account_before_any_s3_request(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            trace = {}
            with self.assertRaises(SystemExit):
                self._execute_import(
                    Path(temp_dir) / "report.json",
                    account="765761474008",
                    trace=trace,
                )
            self.assertEqual(trace["region"], "us-east-1")
            self.assertEqual(trace["s3"].head_calls, [])
            self.assertEqual(trace["s3"].get_calls, [])
            self.assertFalse((Path(temp_dir) / "report.json").exists())

    def test_rejects_wrong_role_in_authorized_account_before_any_s3_request(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "report.json"
            trace = {}
            with self.assertRaises(SystemExit):
                self._execute_import(
                    destination,
                    caller_arn=(
                        "arn:aws:sts::765761474007:assumed-role/OtherQaRole/session"
                    ),
                    trace=trace,
                )
            self.assertEqual(trace["s3"].head_calls, [])
            self.assertEqual(trace["s3"].get_calls, [])
            self.assertFalse(destination.exists())

    def test_rejects_invalid_metadata_on_both_head_and_get(self):
        invalid_metadata = (
            {"VersionId": "different-version"},
            {"ContentLength": 0},
            {"ContentLength": MAX_S3_BODY_BYTES + 1},
            {"ContentLength": True},
            {"ContentType": "text/plain"},
            {"ServerSideEncryption": "aws:kms"},
            {"Metadata": {"result-schema": "wrong", "input-sha256": INPUT_DIGEST}},
            {"Metadata": {
                "result-schema": "bakata-bba-run-result-v1",
                "input-sha256": "not-a-sha256",
            }},
        )
        for target in ("head", "get"):
            for changes in invalid_metadata:
                with self.subTest(target=target, changes=changes):
                    with tempfile.TemporaryDirectory() as temp_dir:
                        kwargs = {f"{target}_changes": changes}
                        trace = {}
                        with self.assertRaises(SystemExit):
                            self._execute_import(
                                Path(temp_dir) / "report.json",
                                trace=trace,
                                **kwargs,
                            )
                        if target == "get":
                            self.assertTrue(trace["body"].closed)
                        self.assertFalse((Path(temp_dir) / "report.json").exists())

    def test_rejects_changed_get_metadata_and_body_length_mismatch(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "report.json"
            with self.assertRaises(SystemExit):
                self._execute_import(
                    destination,
                    get_changes={
                        "Metadata": {
                            "result-schema": "bakata-bba-run-result-v1",
                            "input-sha256": "b" * 64,
                        }
                    },
                )
            self.assertFalse(destination.exists())

        for body_bytes, metadata_size in ((b"", 1), (b"{", 2)):
            with self.subTest(body_length=len(body_bytes)):
                with tempfile.TemporaryDirectory() as temp_dir:
                    destination = Path(temp_dir) / "report.json"
                    changes = {"ContentLength": metadata_size}
                    with self.assertRaises(SystemExit):
                        self._execute_import(
                            destination,
                            body_bytes=body_bytes,
                            head_changes=changes,
                            get_changes=changes,
                        )

    def test_stops_a_body_over_128_kib_and_does_not_overwrite_existing_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "report.json"
            metadata_size = MAX_S3_BODY_BYTES
            changes = {"ContentLength": metadata_size}
            with self.assertRaises(SystemExit):
                self._execute_import(
                    destination,
                    body_bytes=b"x" * (MAX_S3_BODY_BYTES + 1),
                    head_changes=changes,
                    get_changes=changes,
                )
            self.assertLessEqual(destination.stat().st_size, MAX_S3_BODY_BYTES)

        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "report.json"
            destination.write_bytes(b"existing")
            with self.assertRaises(OSError):
                self._execute_import(destination)
            self.assertEqual(destination.read_bytes(), b"existing")

    def test_accepts_exactly_128_kib_body(self):
        payload = b"x" * MAX_S3_BODY_BYTES
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "report.json"
            _, _, _, body = self._execute_import(destination, body_bytes=payload)
            self.assertEqual(destination.stat().st_size, MAX_S3_BODY_BYTES)
            self.assertTrue(body.closed)

    def test_accepts_minimum_one_byte_body(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "report.json"
            self._execute_import(destination, body_bytes=b"x")
            self.assertEqual(destination.read_bytes(), b"x")


class QaDashboardImportAccessTemplateTests(unittest.TestCase):
    def test_grant_is_limited_to_one_qa_object_version_and_role(self):
        template = json.loads(IMPORT_ACCESS_TEMPLATE.read_text(encoding="utf-8"))

        self.assertEqual(set(template["Resources"]), {"BbaQaPinnedReportReadPolicy"})
        self.assertEqual(
            template["Conditions"]["InAuthorizedQaAccount"],
            {"Fn::Equals": [{"Ref": "AWS::AccountId"}, "765761474007"]},
        )
        resource = template["Resources"]["BbaQaPinnedReportReadPolicy"]
        self.assertEqual(resource["Type"], "AWS::IAM::Policy")
        self.assertEqual(resource["Condition"], "InAuthorizedQaAccount")
        properties = resource["Properties"]
        self.assertEqual(
            set(properties),
            {"PolicyName", "Roles", "PolicyDocument"},
        )
        self.assertEqual(properties["PolicyName"], "BbaQaPinnedReportRead")
        self.assertEqual(properties["Roles"], ["BakataQaSSMRole"])
        statements = properties["PolicyDocument"]["Statement"]
        self.assertEqual(len(statements), 1)
        self.assertEqual(
            statements[0],
            {
                "Sid": "ReadOnlyOnePinnedBbaQaReportVersion",
                "Effect": "Allow",
                "Action": "s3:GetObjectVersion",
                "Resource": {
                    "Fn::Sub": (
                        "arn:${AWS::Partition}:s3:::"
                        "bakata-bba-qa-data-765761474007-us-east-1/"
                        "runs/qa/${RunId}/result.json"
                    )
                },
                "Condition": {
                    "StringEquals": {
                        "s3:VersionId": {"Ref": "ResultVersionId"}
                    }
                },
            },
        )
        self.assertEqual(
            set(template["Parameters"]),
            {"RunId", "ResultVersionId"},
        )
        self.assertEqual(
            template["Parameters"]["RunId"]["AllowedPattern"],
            "^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$",
        )
        self.assertEqual(
            template["Parameters"]["ResultVersionId"]["AllowedPattern"],
            "^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$",
        )
        self.assertEqual(
            template["Outputs"]["AuthorizedAccountMatch"]["Value"],
            {"Fn::If": ["InAuthorizedQaAccount", "true", "false"]},
        )


if __name__ == "__main__":
    unittest.main()

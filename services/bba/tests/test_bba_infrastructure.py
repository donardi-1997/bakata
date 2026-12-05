from pathlib import Path
import unittest


REPOSITORY = Path(__file__).resolve().parents[3]
RUNTIME_TEMPLATE = REPOSITORY / "infra" / "bba" / "runtime.yaml"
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


if __name__ == "__main__":
    unittest.main()

import json
from pathlib import Path
import unittest

class BgcInvokerTests(unittest.TestCase):
    def test_unassigned_permission_set_and_exact_policy(self):
        path = Path(__file__).resolve().parents[1] / "infra/github-control/invoker-permission-set.json"
        resources = json.loads(path.read_text(encoding="utf-8"))["Resources"]
        self.assertEqual(set(resources), {"BootstrapPermissionSet"})
        resource = resources["BootstrapPermissionSet"]
        self.assertEqual(resource["Type"], "AWS::SSO::PermissionSet")
        props = resource["Properties"]
        self.assertEqual(set(props), {"InstanceArn", "Name", "Description", "SessionDuration", "InlinePolicy", "Tags"})
        self.assertEqual(props["SessionDuration"], "PT1H")
        self.assertEqual(props["InlinePolicy"]["Statement"], [
            {"Sid": "InvokeBootstrapAlias", "Effect": "Allow", "Action": "lambda:InvokeFunction",
             "Resource": "arn:aws:lambda:us-east-1:765761474007:function:bakata-github-control-audit:bootstrap"},
            {"Sid": "AuthorizeMcpOAuth", "Effect": "Allow",
             "Action": ["signin:AuthorizeOAuth2Access", "signin:CreateOAuth2Token"],
             "Resource": "arn:aws:signin:*:*:service-principal/aws-mcp.amazonaws.com"}])

if __name__ == "__main__":
    unittest.main()

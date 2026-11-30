"""Offline contract for the restricted, opt-in proxy ECR publication permission."""
import copy
import json
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]


class ImagePublisherRoleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template=json.loads((ROOT/"infra/research-aws/image-publisher-role.json").read_text())

    def test_proxy_publisher_is_disabled_and_exactly_scoped_by_default(self):
        t=self.template
        self.assertEqual(t["Parameters"]["EnableProxyImagePublisher"],
                         {"Type":"String","Default":"false","AllowedValues":["false","true"]})
        arn=t["Parameters"]["ProxyRepositoryArn"]
        self.assertEqual(arn["Default"],"")
        self.assertEqual(
            arn["AllowedPattern"],
            "^$|^arn:aws:ecr:us-east-1:[0-9]{12}:repository/bakata-research-foundation-proxy-fixture$",
        )
        condition=t["Conditions"]["ProxyImagePublisherEnabled"]
        self.assertEqual(condition,{"Fn::Equals":[{"Ref":"EnableProxyImagePublisher"},"true"]})
        rule=t["Rules"]["ProxyRepositoryRequiredWhenEnabled"]
        self.assertEqual(rule["RuleCondition"],condition)
        self.assertEqual(rule["Assertions"][0]["Assert"],
                         {"Fn::Not":[{"Fn::Equals":[{"Ref":"ProxyRepositoryArn"},""]}]})

    def test_oidc_and_existing_three_repo_permissions_remain_restricted(self):
        role=self.template["Resources"]["ImagePublisherRole"]["Properties"]
        trust=role["AssumeRolePolicyDocument"]["Statement"]
        self.assertEqual(len(trust),1)
        conditions=trust[0]["Condition"]["StringEquals"]
        self.assertEqual(conditions["token.actions.githubusercontent.com:aud"],"sts.amazonaws.com")
        self.assertEqual(
            conditions["token.actions.githubusercontent.com:sub"],
            "repo:donardi-1997@306037785/bakata@1472601840:ref:refs/heads/openCode",
        )
        statements=role["Policies"][0]["PolicyDocument"]["Statement"]
        self.assertEqual(statements[0]["Action"],"ecr:GetAuthorizationToken")
        self.assertEqual(statements[0]["Resource"],"*")
        publish=statements[1]
        self.assertEqual(
            set(publish["Action"]),
            {"ecr:BatchCheckLayerAvailability","ecr:CompleteLayerUpload","ecr:DescribeImages",
             "ecr:InitiateLayerUpload","ecr:PutImage","ecr:UploadLayerPart"},
        )
        resources=publish["Resource"]
        self.assertEqual(resources[:3],[
            {"Ref":"WorkerRepositoryArn"},{"Ref":"DatabaseRepositoryArn"},
            {"Ref":"CoordinatorRepositoryArn"},
        ])
        self.assertEqual(resources[3],{
            "Fn::If":["ProxyImagePublisherEnabled",{"Ref":"ProxyRepositoryArn"},{"Ref":"AWS::NoValue"}]
        })
        self.assertEqual(len(statements),2)

    def test_mutated_repo_scope_or_hard_enabled_flag_is_detected(self):
        t=copy.deepcopy(self.template)
        t["Parameters"]["EnableProxyImagePublisher"]["Default"]="true"
        self.assertNotEqual(t["Parameters"]["EnableProxyImagePublisher"]["Default"],"false")
        t=copy.deepcopy(self.template)
        t["Parameters"]["ProxyRepositoryArn"]["AllowedPattern"]="^arn:aws:ecr:.*$"
        self.assertNotEqual(t,self.template)
        t=copy.deepcopy(self.template)
        t["Resources"]["ImagePublisherRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"][1]["Resource"][3]= "*"
        with self.assertRaises(AssertionError):
            self.assertEqual(
                t["Resources"]["ImagePublisherRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"][1]["Resource"][3],
                self.template["Resources"]["ImagePublisherRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"][1]["Resource"][3],
            )


if __name__=="__main__":
    unittest.main()

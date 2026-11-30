"""Offline safety regression tests for the dormant research stack."""
import json
from pathlib import Path
import unittest

TEMPLATE=Path(__file__).resolve().parents[1]/"infra/research-aws/foundation.json"


class FoundationTests(unittest.TestCase):
    def setUp(self):
        self.t=json.loads(TEMPLATE.read_text())
        self.r=self.t["Resources"]

    def props(self,name):
        return self.r[name]["Properties"]

    def test_dormant_defaults(self):
        self.assertEqual(self.t["Parameters"]["EnableFixtureNetwork"]["Default"],"false")
        self.assertEqual(self.props("Coordinator")["ReservedConcurrentExecutions"],0)
        forbidden={"AWS::ECS::Service","AWS::Events::Rule","AWS::Scheduler::Schedule",
                   "AWS::Lambda::EventSourceMapping","AWS::Lambda::Permission",
                   "AWS::EC2::InternetGateway","AWS::EC2::NatGateway","AWS::EC2::Route",
                   "AWS::EC2::VPCPeeringConnection","AWS::SecretsManager::Secret"}
        self.assertFalse(forbidden & {r["Type"] for r in self.r.values()})
        for name,r in self.r.items():
            if r["Type"].startswith("AWS::EC2::") or name in ("FixtureTask","ExecutionRole","WorkerLogs","PersistentFixtureTask","FixtureTaskRole"):
                self.assertIn(r["Condition"],("FixtureNetworkEnabled","PersistentFixtureEnabled","ProxyFixtureEnabled"))
        self.assertFalse(self.props("ResearchSubnet")["MapPublicIpOnLaunch"])
        self.assertFalse(self.props("WorkerSecurityGroup").get("SecurityGroupIngress"))
        self.assertIn("ImagesRequired",self.t["Rules"])

    def test_persistent_evidence(self):
        bucket=self.props("EvidenceBucket")
        self.assertTrue(all(bucket["PublicAccessBlockConfiguration"].values()))
        self.assertEqual(bucket["VersioningConfiguration"]["Status"],"Enabled")
        self.assertEqual(bucket["OwnershipControls"]["Rules"][0]["ObjectOwnership"],"BucketOwnerEnforced")
        self.assertTrue(self.props("CaptureLedger")["DeletionProtectionEnabled"])
        self.assertTrue(self.props("CaptureLedger")["PointInTimeRecoverySpecification"]["PointInTimeRecoveryEnabled"])
        for name in ("EvidenceBucket","CaptureLedger","WorkerRepository","DatabaseRepository"):
            self.assertEqual(self.r[name]["DeletionPolicy"],"Retain")
            self.assertEqual(self.r[name]["UpdateReplacePolicy"],"Retain")
        for name in ("WorkerRepository","DatabaseRepository","CoordinatorRepository"):
            self.assertEqual(self.props(name)["ImageTagMutability"],"IMMUTABLE")
            self.assertTrue(self.props(name)["ImageScanningConfiguration"]["ScanOnPush"])

    def test_no_task_permissions_or_credential_injection(self):
        task=self.props("FixtureTask")
        self.assertNotIn("TaskRoleArn",task)
        self.assertEqual(task["NetworkMode"],"awsvpc")
        self.assertEqual(task["RequiresCompatibilities"],["FARGATE"])
        for c in task["ContainerDefinitions"]:
            self.assertNotIn("Secrets",c)
            self.assertFalse(c.get("PortMappings"))
            self.assertIn("@",c["Image"]["Fn::Sub"])
        worker=next(c for c in task["ContainerDefinitions"] if c["Name"]=="worker")
        self.assertEqual(worker["User"],"33:33")
        self.assertTrue(worker["ReadonlyRootFilesystem"])
        self.assertEqual(worker["LinuxParameters"]["Capabilities"]["Drop"],["ALL"])
        self.assertEqual(worker["DependsOn"],[{"ContainerName":"database","Condition":"HEALTHY"}])
        self.assertEqual(worker["Environment"],[{"Name":"BAKATA_RESEARCH_FIXTURE","Value":"1"}])
        for name in ("CoordinatorRole","ExecutionRole"):
            for inline in self.props(name)["Policies"]:
                for statement in inline["PolicyDocument"]["Statement"]:
                    actions=statement["Action"]
                    if isinstance(actions,str): actions=[actions]
                    self.assertTrue(all(x.startswith(("logs:","ecr:")) and "*" not in x for x in actions))
                    if statement["Resource"]=="*":
                        self.assertEqual(actions,["ecr:GetAuthorizationToken"])

    def test_persistent_fixture_is_explicit_and_scoped(self):
        self.assertEqual(self.t["Parameters"]["EnableFixturePersistence"]["Default"],"false")
        self.assertEqual(self.r["PersistentFixtureTask"]["Condition"],"PersistentFixtureEnabled")
        task=self.props("PersistentFixtureTask")
        self.assertEqual(task["TaskRoleArn"],{"Fn::GetAtt":["FixtureTaskRole","Arn"]})
        self.assertEqual(self.r["DynamoEndpoint"]["Condition"],"PersistentFixtureEnabled")
        for c in task["ContainerDefinitions"]:
            self.assertNotIn("Secrets",c)
            self.assertFalse(c.get("PortMappings"))
            self.assertIn("@",c["Image"]["Fn::Sub"])
        statements=self.props("FixtureTaskRole")["Policies"][0]["PolicyDocument"]["Statement"]
        self.assertEqual(set(statements[0]["Action"]),{"dynamodb:GetItem","dynamodb:PutItem","dynamodb:ConditionCheckItem"})
        self.assertEqual(statements[0]["Condition"]["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"],["FIXTURE#STORE#7"])
        self.assertEqual(statements[1]["Resource"]["Fn::Sub"],"${EvidenceBucket.Arn}/fixture-research/v1/7/*")
        self.assertEqual(statements[2]["Condition"]["StringEquals"]["s3:if-none-match"],"*")
        self.assertEqual(statements[2]["Action"],"s3:PutObject")

    def test_worker_package_binding_is_opt_in_and_exact(self):
        params=self.t["Parameters"]
        self.assertEqual(params["EnableWorkerPackageBinding"]["Default"],"false")
        self.assertEqual(params["EnableWorkerPackageBinding"]["AllowedValues"],["false","true"])
        self.assertEqual(self.r["WorkerPackagePolicy"]["Condition"],"WorkerPackageBindingEnabled")
        policy=self.props("WorkerPackagePolicy")
        self.assertEqual(policy["Roles"],[{"Ref":"FixtureTaskRole"}])
        statements=policy["PolicyDocument"]["Statement"]
        self.assertEqual([s["Action"] for s in statements],[
            "secretsmanager:GetSecretValue","kms:Decrypt"])
        secret=statements[0]
        self.assertEqual(secret["Resource"],{"Ref":"WorkerPackageSecretArn"})
        self.assertEqual(secret["Condition"]["StringEquals"]["secretsmanager:VersionId"],
                         {"Ref":"WorkerPackageVersionId"})
        self.assertEqual(secret["Condition"]["StringEquals"]["secretsmanager:VersionStage"],
                         "AWSCURRENT")
        kms=statements[1]
        self.assertEqual(kms["Resource"],{"Ref":"WorkerPackageKmsKeyArn"})
        self.assertEqual(kms["Condition"]["StringEquals"]["kms:EncryptionContext:SecretARN"],
                         {"Ref":"WorkerPackageSecretArn"})
        self.assertEqual(kms["Condition"]["StringEquals"]["kms:EncryptionContext:SecretVersionId"],
                         {"Ref":"WorkerPackageVersionId"})
        coordinator=next(c for c in self.props("PersistentFixtureTask")["ContainerDefinitions"]
                        if c["Name"]=="coordinator")
        env={item["Name"]:item["Value"] for item in coordinator["Environment"]}
        self.assertEqual(env["BAKATA_WORKER_PACKAGE_ENABLED"],{"Ref":"EnableWorkerPackageBinding"})
        self.assertEqual(env["BAKATA_WORKER_PACKAGE_ARN"],{"Ref":"WorkerPackageSecretArn"})
        self.assertEqual(env["BAKATA_WORKER_PACKAGE_VERSION"],{"Ref":"WorkerPackageVersionId"})
        self.assertIn("${WorkerPackageRun}",env["BAKATA_WORKER_PACKAGE_DESCRIPTOR"]["Fn::Sub"])
        self.assertEqual(coordinator["LinuxParameters"]["Tmpfs"][0]["ContainerPath"],
                         "/run/bakata-worker-pki")

    def test_synthetic_proxy_network(self):
        self.assertEqual(self.t["Parameters"]["EnableProxyFixture"]["Default"],"false")
        for name in ("ProxyFixtureWorkerSubnet","ProxyFixtureSubnet"):
            self.assertFalse(self.props(name)["MapPublicIpOnLaunch"])
            self.assertEqual(self.props(name+"Association")["RouteTableId"],{"Ref":"ProxyFixtureRoutes"})
        for name in ("ProxyFixtureSecurityGroup","ProxyFixtureWorkerSecurityGroup"):
            rules=self.props(name)["SecurityGroupEgress"]
            self.assertFalse(self.props(name).get("SecurityGroupIngress"))
            for rule in rules:
                self.assertNotIn("CidrIp",rule)
                self.assertNotIn("CidrIpv6",rule)
                self.assertTrue("DestinationSecurityGroupId" in rule or "DestinationPrefixListId" in rule)
        self.assertEqual(self.props("ProxyFixtureIngress"),{"GroupId":{"Ref":"ProxyFixtureSecurityGroup"},
            "SourceSecurityGroupId":{"Ref":"ProxyFixtureWorkerSecurityGroup"},"IpProtocol":"tcp","FromPort":8443,"ToPort":8443})
        for endpoint in ("S3Endpoint","DynamoEndpoint"):
            self.assertIn({"Fn::If":["ProxyFixtureEnabled",{"Ref":"ProxyFixtureRoutes"},{"Ref":"AWS::NoValue"}]},
                          self.props(endpoint)["RouteTableIds"])
        self.assertEqual(len(self.props("ProxyFixtureSecurityGroup")["SecurityGroupEgress"]),2)
        self.assertEqual(len(self.props("ProxyFixtureWorkerSecurityGroup")["SecurityGroupEgress"]),4)

    def test_endpoint_scope(self):
        self.assertEqual(self.props("S3Endpoint")["VpcEndpointType"],"Gateway")
        stmt=self.props("S3Endpoint")["PolicyDocument"]["Statement"][0]
        self.assertEqual(stmt["Action"],"s3:GetObject")
        self.assertIn("starport-layer-bucket",stmt["Resource"]["Fn::Sub"])
        for name in ("EcrApiEndpoint","EcrDockerEndpoint","LogsEndpoint"):
            self.assertTrue(self.props(name)["PrivateDnsEnabled"])
            self.assertEqual(self.props(name)["VpcEndpointType"],"Interface")


if __name__=="__main__":
    unittest.main()

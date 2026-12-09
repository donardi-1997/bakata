import copy
import unittest

import bakata_ops_targets as targets
import bakata_ops_release as plan
import bakata_ops_direct_release as direct
import bakata_ops_release_identity as identity


def inventory():
    hosts=[]; nodes=[]
    for d in targets.DESTINATIONS.values():
        hosts.append({"arn":d.lightsail_arn,"name":d.lightsail_name,
                      "privateIpAddress":d.private_ip,"location":{"regionName":targets.REGION},
                      "state":{"name":"running"}})
        nodes.append({"InstanceId":d.managed_instance,"IPAddress":d.private_ip,
                      "ResourceType":"ManagedInstance","PlatformType":"Linux","PingStatus":"Online"})
    return {"account":targets.ACCOUNT,"region":targets.REGION,"lightsail":hosts,"ssm":nodes}


class ReleaseTargetTests(unittest.TestCase):
    def test_single_registry_matches_replacement_identity(self):
        self.assertEqual(plan.TARGETS["production"],"bakata-prod-2gb")
        self.assertEqual(plan.TARGET_BINDINGS["production"]["lightsail_name"],"bakata-prod-2gb")
        self.assertEqual(plan.TARGET_BINDINGS["qa"]["activation"],"paused")
        for target,node in (("production","mi-071156ed6317fad48"),("qa","mi-0a10430256ad6f22d")):
            self.assertEqual(direct.target_digest(target),direct.digest({
                "account":"765761474007","region":"us-east-1",
                "environment":target,"managed_instance":node}))
            self.assertEqual(identity.expected_role(target)["managed_instance"],node)
            r=targets.validate_inventory(target,**inventory())
            self.assertEqual(r["inventory_correlation"],"matched")
            self.assertFalse(r["host_identity_verified"])
            self.assertFalse(r["deployment_authorized"])
            self.assertFalse(r["execution_enabled"])

    def test_retired_production_binding_cannot_be_reused(self):
        old_node = "mi-03c850e1e5e8f0cc5"
        old_digest = direct.digest({"account": targets.ACCOUNT, "region": targets.REGION,
                                    "environment": "production", "managed_instance": old_node})
        self.assertNotEqual(direct.target_digest("production"), old_digest)
        obs = inventory()
        obs["lightsail"][0].update(name="bakata-dev-2gb", privateIpAddress="172.26.1.7",
                                    arn="arn:aws:lightsail:us-east-1:765761474007:Instance/07518253-92de-442a-9895-a00cc3522110")
        obs["ssm"][0].update(InstanceId=old_node, IPAddress="172.26.1.7")
        with self.assertRaises(ValueError):
            targets.validate_inventory("production", **obs)
        self.assertEqual(plan.TARGET_BINDINGS["production"]["activation"], "not-configured")

    def test_wrong_target_and_ambiguous_inventory(self):
        for target in ("dev","bakata-dev-2gb","bakata-prod-2gb",None,[]):
            with self.assertRaises(ValueError):
                targets.validate_inventory(target,**inventory())
        for field in ("lightsail","ssm"):
            obs=inventory()
            obs[field].append(copy.deepcopy(obs[field][0]))
            with self.assertRaises(ValueError):
                targets.validate_inventory("production",**obs)

    def test_inventory_drift_rejected(self):
        for field,value in (("arn","wrong"),("name","bakata-dev-2gb"),("privateIpAddress","172.26.4.126"),
                            ("state",{"name":"stopped"}),("location",{"regionName":"us-east-2"})):
            obs=inventory();obs["lightsail"][0][field]=value
            with self.assertRaises(ValueError):
                targets.validate_inventory("production",**obs)
        for field,value in (("IPAddress","172.26.4.126"),("InstanceId","mi-0a10430256ad6f22d"),
                            ("PingStatus","ConnectionLost"),("PlatformType","Windows")):
            obs=inventory();obs["ssm"][0][field]=value
            with self.assertRaises(ValueError):
                targets.validate_inventory("production",**obs)
        for field in ("account","region"):
            obs=inventory();obs[field]="wrong"
            with self.assertRaises(ValueError):
                targets.validate_inventory("production",**obs)


if __name__=="__main__":
    unittest.main()

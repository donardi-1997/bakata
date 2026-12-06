import unittest
from unittest.mock import patch
import bakata_ops_dashboard as ops

def instance(name, tag="development"):
    return {"name": name, "tags": [{"key":"Project","value":"bakata"},{"key":"Environment","value":tag}],
            "location":{"regionName":"us-east-1"}, "state":{"name":"running"}, "isStaticIp":True}

class ControlTests(unittest.TestCase):
    def test_two_aliases(self):
        result = ops.select_instances([instance("bakata-dev-2gb"), instance("bakata-qa-2gb","qa")])
        self.assertEqual(set(result), {"production","qa"})
        self.assertEqual(result["production"]["actual"], "bakata-dev-2gb")
        self.assertEqual(result["qa"]["tag"], "qa")
    def test_ambiguity_fails_closed(self):
        result = ops.select_instances([instance("bakata-dev-2gb"), instance("bakata-prod-2gb")])
        self.assertEqual(result["production"]["state"],"unknown")
        self.assertIsNone(result["production"]["actual"])
    def test_account_guard(self):
        with patch.object(ops,"aws",return_value={"Account":"000000000000"}) as aws, patch.object(ops,"github",side_effect=RuntimeError):
            data=ops.collect("bakata","111111111111")
        self.assertFalse(data["sources"]["aws"])
        self.assertEqual(aws.call_count,1)
    def test_classification(self):
        row={"id":1,"path":".github/workflows/qa-deploy.yml","conclusion":"success","head_sha":"a"*40}
        self.assertEqual(ops.run_summary(row)["kind"],"BQI · no Lightsail")
        self.assertIsNone(ops.deployment_summary({"environment":"bqi-qa-deploy","sha":"a"*40},[]))
        self.assertEqual(ops.deployment_summary({"environment":"production","sha":"a"*40},[])["state"],"unknown")
    def test_escape_and_no_fabricated_runtime(self):
        data={"instances":ops.select_instances([instance("bakata-dev-2gb")]),"runs":[ops.run_summary({"id":7,"name":"<script>alert(1)</script>","head_sha":"a"*40,"conclusion":"success"})]}
        page=ops.render(data)
        self.assertIn("&lt;script&gt;",page)
        self.assertNotIn("<script>",page)
        self.assertIn("Commit activo en servidor</dt><dd>Sin verificar",page)
        self.assertIn("bakata-prod-2gb",page)
        self.assertIn("https://qa.bakata.store/wp-admin/",page)
        self.assertNotIn("<form",page)
    def test_wrong_project(self):
        row=instance("bakata-prod-2gb"); row["tags"]=[]
        self.assertIsNone(ops.select_instances([row])["production"]["actual"])

if __name__ == "__main__":
    unittest.main()

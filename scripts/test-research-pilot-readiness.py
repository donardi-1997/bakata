import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest

spec=importlib.util.spec_from_file_location("readiness",Path(__file__).with_name("research-pilot-readiness.py"))
audit=importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)

class ReadinessTests(unittest.TestCase):
    def test_baseline_no_go(self):
        report=audit.inspect()
        self.assertEqual(report["static_errors"],[])
        self.assertEqual(len(report["static_checks"]),8)
        self.assertEqual(report["decision"],"NO-GO")
        self.assertFalse(report["live_authorized"])

    def test_mutations(self):
        for mutation in ("enabled","extra","service"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                target=root/"infra"/"research-aws"
                target.mkdir(parents=True)
                for name in audit.TEMPLATES:
                    shutil.copyfile(audit.ROOT/"infra"/"research-aws"/name,target/name)
                p=target/"pair-controller.json"
                obj=json.loads(p.read_text())
                if mutation=="enabled": obj["Parameters"]["EnablePairLaunch"]["Default"]="true"
                elif mutation=="extra": obj["Parameters"]["EnableUnexpected"]={"Default":"false","AllowedValues":["false","true"]}
                else: obj["Resources"]["Unexpected"]={"Type":"AWS::ECS::Service"}
                p.write_text(json.dumps(obj))
                result=audit.inspect(root)
                self.assertTrue(result["static_errors"])
                self.assertEqual(result["decision"],"NO-GO")
                self.assertFalse(result["live_authorized"])

if __name__=="__main__": unittest.main()

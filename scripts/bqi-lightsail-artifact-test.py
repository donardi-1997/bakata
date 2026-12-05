#!/usr/bin/env python3
import hashlib, importlib.util, json, tempfile, unittest, zipfile
from pathlib import Path
spec=importlib.util.spec_from_file_location("artifact",Path(__file__).with_name("bqi-lightsail-artifact.py"))
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

class ArtifactTest(unittest.TestCase):
    def test_verified_and_negative(self):
        with tempfile.TemporaryDirectory() as d:
            z=Path(d)/"fixture.zip"; m=Path(d)/"checksums.json"
            data=b"<?php\n/* Version: 11.3.1\n * Version: 11.3.1\n */"
            with zipfile.ZipFile(z,"w") as out:
                out.writestr("woocommerce/woocommerce.php",data)
            sha=hashlib.sha256(z.read_bytes()).hexdigest()
            m.write_text(json.dumps({"files":{"woocommerce.php":{"sha256":hashlib.sha256(data).hexdigest()}}}))
            self.assertEqual(module.verify(z,m,sha),1)
            with self.assertRaises(ValueError): module.verify(z,m,"0"*64)
            m.write_text('{"files":{}}')
            with self.assertRaises(ValueError): module.verify(z,m,sha)
            with zipfile.ZipFile(z,"a") as out: out.writestr("woocommerce/../unsafe",b"x")
            with self.assertRaises(ValueError): module.verify(z,m,hashlib.sha256(z.read_bytes()).hexdigest())
if __name__=="__main__": unittest.main()

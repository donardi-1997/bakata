import tempfile
import hashlib
import unittest
from pathlib import Path
from intelligence.local_onnx_e5 import verified, LocalOnnxE5


class ArtifactTests(unittest.TestCase):
    def test_artifact_hash_size_and_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"artifact"
            p.write_bytes(b"sample")
            digest=hashlib.sha256(b"sample").hexdigest()
            self.assertEqual(verified(p,digest,10),str(p))
            for h,cap in (("0"*64,10),(digest,1)):
                with self.assertRaises(ValueError): verified(p,h,cap)
            link=Path(d)/"link";link.symlink_to(p)
            with self.assertRaises(ValueError): verified(link,digest,10)
    def test_missing_model(self):
        with self.assertRaises(ValueError): LocalOnnxE5("relative")

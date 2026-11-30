import unittest
from unittest.mock import Mock,patch

from intelligence.research_proxy_bootstrap import bootstrap


NOW=1_700_000_000
DESCRIPTOR={
    "schema":"bakata-fixture-mtls-package-v1",
    "run":"fixture-bootstrap",
    "role":"proxy",
    "until":NOW+300,
    "ca_sha256":"a"*64,
    "leaf_sha256":"b"*64,
    "peer":"c"*64,
}
BINDING={
    "descriptor":DESCRIPTOR,
    "secret_id":"fixture-secret/fixture-bootstrap/proxy",
    "version":"d"*32,
}


class ProxyBootstrapTests(unittest.TestCase):
    def test_materializes_only_exact_proxy_binding(self):
        reader=Mock()
        root=object()
        result={"state":"ready","role":"proxy","provider_queries":0}
        with patch("intelligence.research_proxy_bootstrap.load_version",return_value=b"opaque") as load:
            with patch("intelligence.research_proxy_bootstrap.materialize",return_value=result) as materialize:
                self.assertEqual(bootstrap(reader,BINDING,root,clock=lambda:NOW),result)
        load.assert_called_once_with(reader,BINDING,now=NOW)
        materialize.assert_called_once_with(b"opaque",DESCRIPTOR,root,clock=unittest.mock.ANY)

    def test_rejects_nonproxy_or_read_failure_without_retry_or_leak(self):
        worker=dict(BINDING,descriptor=dict(DESCRIPTOR,role="worker",peer="proxy.fixture-bootstrap.invalid"))
        with self.assertRaisesRegex(ValueError,"Pinned proxy bootstrap unavailable"):
            bootstrap(Mock(),worker,object(),clock=lambda:NOW)
        reader=Mock()
        secret="synthetic-private-material"
        with patch("intelligence.research_proxy_bootstrap.load_version",side_effect=RuntimeError(secret)) as load:
            with self.assertRaisesRegex(ValueError,"Pinned proxy bootstrap unavailable") as error:
                bootstrap(reader,BINDING,object(),clock=lambda:NOW)
        self.assertEqual(load.call_count,1)
        self.assertNotIn(secret,str(error.exception))
        self.assertTrue(error.exception.__suppress_context__)


if __name__=="__main__":
    unittest.main()

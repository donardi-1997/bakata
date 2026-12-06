import unittest
from unittest.mock import Mock
from test_observed_market import packet, NOW
from intelligence.agentcore_discovery import discover, EXCLUDED

class AgentCoreTests(unittest.TestCase):
    def test_one_call_and_citations_only(self):
        invoke=Mock(return_value={"results":[
            {"title":"Termo acero","url":"https://www.falabella.com.co/producto","text":"$19900"},
            {"title":"Blocked","url":"https://www.olimpica.com/producto"},
            {"title":"Unsafe","url":"https://user:pass@example.com/a"}]})
        out=discover(packet(), now=NOW, invoke=invoke, enabled=True)
        invoke.assert_called_once()
        args=invoke.call_args.kwargs
        self.assertEqual(args["webSearchId"],"web-search.v1")
        self.assertEqual(args["maxResults"],3)
        self.assertIn("olimpica.com",args["filters"]["domainFilter"]["exclude"])
        self.assertNotIn("A01",args["searchQuery"])
        self.assertNotIn("Tienda",args["searchQuery"])
        self.assertEqual(len(out["references"]),1)
        self.assertIsNone(out["references"][0]["price_cop"])
        self.assertEqual(out["references"][0]["equivalence"],"unreviewed")
        self.assertFalse(out["persistence_authorized"])
        self.assertNotIn("19900",str(out))
    def test_disabled_or_stale_never_calls(self):
        invoke=Mock()
        with self.assertRaises(ValueError): discover(packet(),now=NOW,invoke=invoke)
        with self.assertRaises(ValueError): discover(packet(),now=NOW+86401,invoke=invoke,enabled=True)
        invoke.assert_not_called()
    def test_error_propagates_without_retry(self):
        invoke=Mock(side_effect=RuntimeError("service unavailable"))
        with self.assertRaises(RuntimeError): discover(packet(),now=NOW,invoke=invoke,enabled=True)
        invoke.assert_called_once()
    def test_bad_response_and_empty_are_distinct(self):
        invoke=Mock(return_value={"results":[]})
        self.assertEqual(discover(packet(),now=NOW,invoke=invoke,enabled=True)["references"],[])
        invoke=Mock(return_value={"results":[{}]*4})
        with self.assertRaises(ValueError): discover(packet(),now=NOW,invoke=invoke,enabled=True)

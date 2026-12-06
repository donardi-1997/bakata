import unittest
from unittest.mock import Mock
from test_observed_market import packet, NOW, AT
from intelligence.observed_market import canonical, digest
import json
from intelligence.agentcore_discovery import discover, EXCLUDED

class AgentCoreTests(unittest.TestCase):
    def test_one_call_and_citations_only(self):
        invoke=Mock(return_value={"results":[
            {"title":"Termo acero 500 ml","url":"https://www.falabella.com.co/product/123","text":"$19900"},
            {"title":"Blocked","url":"https://www.olimpica.com/producto"},
            {"title":"Unsafe","url":"https://user:pass@example.com/a"}]})
        out=discover(packet(), now=NOW, invoke=invoke, enabled=True)
        invoke.assert_called_once()
        args=invoke.call_args.kwargs
        self.assertEqual(args["webSearchId"],"web-search.v1")
        self.assertEqual(args["maxResults"],3)
        self.assertIn("olimpica.com",args["filters"]["domainFilter"]["exclude"])
        self.assertIn("500 ml",args["searchQuery"])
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

    def pilot_packet(self):
        p=packet()
        row=json.loads(p["payload"])
        row["title"]="LIMPIA VASO"
        p["payload"]=canonical(row)
        p["observation_digest"]=digest(p["payload"])
        p["request_id"]=digest(canonical(["observed-research-intent-v1",p["identity"],AT,p["observation_digest"]]))
        return p

    def test_real_pilot_irrelevant_results_rejected(self):
        invoke=Mock(return_value={"results":[
            {"title":"Supermarket Prices in Colombia · Apify","url":"https://apify.com/youthful_colleague/olimpica-scraper"},
            {"title":"Club Olimpia","url":"https://store.clubolimpia.com.py/shop/category/merchandising-vasos-termicos-46"},
            {"title":"Copas y vasos Precio y Donde comprar","url":"https://www.rappi.com.co/retail/copas-y-vasos"}]})
        result=discover(self.pilot_packet(),now=NOW,invoke=invoke,enabled=True)
        self.assertEqual(result["returned_count"],3)
        self.assertEqual(result["references"],[])
        self.assertIn("cepillo limpia vasos con ventosa",invoke.call_args.kwargs["searchQuery"])
        self.assertFalse(result["coverage_verified"])

    def test_specific_comparables_only(self):
        invoke=Mock(return_value={"results":[
            {"title":"Cepillo Para copas y vasos con soporte ventosa TRIPLE CLEAN","url":"https://www.falabella.com.co/falabella-co/product/146775094/cepillo/146775095"},
            {"title":"Cepillo De Mano Vasos VANYPLAS","url":"https://homecenter.falabella.com.co/homecenter-co/product/118868629/cepillo/118868630"},
            {"title":"Cepillo vasos plata","url":"https://www.homecenter.com.co/homecenter-co/product/189094/cepillo-vasos-plata/189094/"}]})
        result=discover(self.pilot_packet(),now=NOW,invoke=invoke,enabled=True)
        self.assertEqual(len(result["references"]),1)
        self.assertEqual(result["references"][0]["equivalence"],"unreviewed")
        self.assertIsNone(result["references"][0]["price_cop"])
        invoke.assert_called_once()

    def test_measurement_conflict_and_category(self):
        invoke=Mock(return_value={"results":[
            {"title":"Termo acero 1 L","url":"https://www.falabella.com.co/product/1"},
            {"title":"Termo acero 500 ml","url":"https://www.falabella.com.co/category/termos"},
            {"title":"Termo acero 500 ml","url":"https://www.falabella.com.co/product/3"}]})
        result=discover(packet(),now=NOW,invoke=invoke,enabled=True)
        self.assertEqual(len(result["references"]),1)

    def test_unobserved_variant_dimension_is_not_a_relevant_reference(self):
        invoke=Mock(return_value={"results":[
            {"title":"Termo acero 500 ml 2 piezas",
             "url":"https://www.falabella.com.co/product/count"},
            {"title":"Termo acero 500 ml 1 L",
             "url":"https://www.falabella.com.co/product/multi-size"}]})
        result=discover(packet(),now=NOW,invoke=invoke,enabled=True)
        self.assertEqual(result["references"],[])

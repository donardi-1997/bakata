import json
import unittest
from unittest.mock import Mock
from test_observed_market import packet, NOW, AT
from intelligence.observed_market import canonical, digest
from intelligence.grounded_query import choose, choose_deterministic, verify_plan, MODEL
from intelligence.agentcore_pilot_worker import run_once

def ambiguous():
    p=packet()
    row=json.loads(p["payload"])
    row["title"]="LIMPIA VASO"
    p["payload"]=canonical(row)
    p["observation_digest"]=digest(p["payload"])
    p["request_id"]=digest(canonical(["observed-research-intent-v1",p["identity"],AT,p["observation_digest"]]))
    return p

def reference(p,title):
    return {"observed_at":p["observed_at"],"observation_digest":p["observation_digest"],
            "title":title,"provenance":"operator-entered"}

def response(text):
    return {"stopReason":"end_turn","output":{"message":{"content":[{"text":text}]}}}

class QueryTests(unittest.TestCase):
    def test_grounded_choice_and_no_secret_fields(self):
        p=ambiguous()
        model=Mock(return_value=response('{"selected":1}'))
        result=choose(p,[reference(p,"Cepillo para vasos con ventosa")],now=NOW,converse=model,enabled=True)
        self.assertEqual(result["candidate"],"cepillo para vasos con ventosa")
        self.assertFalse(result["commercial_authorized"])
        model.assert_called_once()
        args=model.call_args.kwargs
        self.assertEqual(args["modelId"],MODEL)
        self.assertEqual(args["inferenceConfig"]["maxTokens"],256)
        self.assertNotIn("toolConfig",args)
        text=args["messages"][0]["content"][0]["text"]
        self.assertNotIn("A01",text)
        self.assertNotIn("12500",text)
        self.assertNotIn("Tienda",text)

    def test_no_references_or_conflicting_measure_no_inference(self):
        p=packet();model=Mock()
        for refs in ([],[reference(p,"Termo acero 1 L")],[reference(p,"Termo acero")],
                     [reference(p,"Batería inalámbrica para taladro")],
                     [reference(p,"Termo acero 500 ml 2 piezas")],
                     [reference(p,"Termo acero 500 ml 1 L")]):
            result=choose(p,refs,now=NOW,converse=model,enabled=True)
            self.assertEqual(result["candidate"],"termo acero 500 ml")
        model.assert_not_called()

    def test_irrelevant_reference_cannot_be_selected_or_forged(self):
        p=ambiguous();model=Mock(return_value=response('{"selected":1}'))
        result=choose(p,[reference(p,"Termo acero 500 ml")],now=NOW,converse=model,enabled=True)
        self.assertEqual(result["candidate"],"limpia vaso")
        model.assert_not_called()
        forged={"schema":"bakata-grounded-query-choice-v1","request_id":p["request_id"],
                "observation_digest":p["observation_digest"],"candidate":"termo acero 500 ml",
                "options":["limpia vaso","termo acero 500 ml"],"selected":1,"commercial_authorized":False}
        with self.assertRaises(ValueError):
            verify_plan(p,forged,now=NOW)

    def test_extra_measure_value_cannot_be_added_to_variant(self):
        p=packet();reference_row=reference(p,"Termo acero 500 ml 1 L")
        result=choose(p,[reference_row],now=NOW,converse=Mock(),enabled=True)
        self.assertEqual(result["candidate"],"termo acero 500 ml")
        forged={"schema":"bakata-grounded-query-choice-v1","request_id":p["request_id"],
                "observation_digest":p["observation_digest"],"candidate":"termo acero 500 ml 1 l",
                "options":["termo acero 500 ml","termo acero 500 ml 1 l"],
                "selected":1,"commercial_authorized":False}
        with self.assertRaises(ValueError):
            verify_plan(p,forged,now=NOW)

    def test_count_variants_are_exact_not_physical_tolerance(self):
        from intelligence.market_matching import same_measure_dimensions
        self.assertFalse(same_measure_dimensions("Termo acero 500 ml 10 piezas",
                                                "Termo acero 500 ml 11 piezas"))
        self.assertFalse(same_measure_dimensions("Termo acero 2x500ml",
                                                "Termo acero 500 ml"))
        self.assertTrue(same_measure_dimensions("Termo acero 2x500ml",
                                               "Termo acero 2 x 500 ml"))

    def test_unobserved_variant_dimension_cannot_be_selected_or_forged(self):
        p=packet();model=Mock(return_value=response('{"selected":1}'))
        result=choose(p,[reference(p,"Termo acero 500 ml 2 piezas")],
                      now=NOW,converse=model,enabled=True)
        self.assertEqual(result["candidate"],"termo acero 500 ml")
        model.assert_not_called()
        forged={"schema":"bakata-grounded-query-choice-v1","request_id":p["request_id"],
                "observation_digest":p["observation_digest"],"candidate":"termo acero 500 ml 2 piezas",
                "options":["termo acero 500 ml","termo acero 500 ml 2 piezas"],
                "selected":1,"commercial_authorized":False}
        with self.assertRaises(ValueError):
            verify_plan(p,forged,now=NOW)

    def test_stale_reference_and_disabled_no_inference(self):
        p=packet();model=Mock();r=reference(p,"Termo acero")
        with self.assertRaises(ValueError):
            choose(p,[r],now=NOW,converse=model)
        r["observation_digest"]="0"*64
        with self.assertRaises(ValueError):
            choose(p,[r],now=NOW,converse=model,enabled=True)
        model.assert_not_called()

    def test_invalid_choices_and_tools_fail_closed(self):
        p=ambiguous()
        for raw in ('{"selected":2}','{"selected":true}','{"selected":1,"query":"inventado"}',
                    '{"selected":0,"selected":1}','not json'):
            model=Mock(return_value=response(raw))
            with self.assertRaises(ValueError):
                choose(p,[reference(p,"Cepillo para vasos con ventosa")],now=NOW,converse=model,enabled=True)
            model.assert_called_once()
        model=Mock(return_value={"stopReason":"tool_use","output":{"message":{"content":[]}}})
        with self.assertRaises(ValueError):
            choose(p,[reference(p,"Cepillo para vasos con ventosa")],now=NOW,converse=model,enabled=True)

    def test_worker_reserves_before_model_and_search(self):
        p=ambiguous(); events=[]
        def claim(*args):
            events.append("claim");return {"attempt_id":"a"*64,"snapshot":p}
        def model(**kwargs):
            events.append("model");return response('{"selected":1}')
        def search(**kwargs):
            events.append("search")
            self.assertIn("cepillo para vasos con ventosa",kwargs["searchQuery"])
            return {"results":[{"title":"Cepillo para vasos con ventosa","url":"https://www.falabella.com.co/product/1"},
                               {"title":"Termo acero 500 ml","url":"https://www.falabella.com.co/product/2"}]}
        def finish(*args):
            events.append("finish");self.assertEqual(args[2:],("completed",2,1))
        result=run_once(p["identity"],p["request_id"],claim=claim,finish=finish,invoke=search,
                        clock=lambda:NOW,planner=lambda s,n:choose(s,[reference(p,"Cepillo para vasos con ventosa")],
                                                                   now=n,converse=model,enabled=True))
        self.assertEqual(events,["claim","model","search","finish"])
        self.assertEqual(len(result["references"]),1)
        self.assertEqual(result["references"][0]["title"],"Cepillo para vasos con ventosa")
        self.assertEqual(result["query_strategy"],"grounded-choice-v1")
        self.assertFalse(result["commercial_authorized"])

    def test_model_failure_consumes_attempt_no_search(self):
        p=ambiguous();invoke=Mock();finish=Mock()
        model=Mock(return_value=response('{"selected":99}'))
        with self.assertRaises(ValueError):
            run_once(p["identity"],p["request_id"],claim=lambda *_:{"attempt_id":"a"*64,"snapshot":p},
                      finish=finish,invoke=invoke,clock=lambda:NOW,
                      planner=lambda s,n:choose(s,[reference(p,"Cepillo para vasos con ventosa")],
                                                now=n,converse=model,enabled=True))
        invoke.assert_not_called()
        finish.assert_called_once_with(p["request_id"],"a"*64,"uncertain",None,None)


class DeterministicQueryTests(unittest.TestCase):
    def test_known_alias_single_reference_and_ambiguity(self):
        p = ambiguous()
        a = reference(p, "Cepillo para vasos con ventosa")
        b = reference(p, "Cepillo para copas con ventosa")
        for refs, expected in (([], "limpia vaso"), ([a], "cepillo para vasos con ventosa"),
                               ([a, a], "cepillo para vasos con ventosa"),
                               ([a, b], "limpia vaso"), ([b, a], "limpia vaso")):
            plan = choose_deterministic(p, refs, now=NOW, enabled=True)
            self.assertEqual(plan["candidate"], expected)
            self.assertFalse(plan["commercial_authorized"])
            self.assertEqual(plan, verify_plan(p, plan, now=NOW))

    def test_normal_titles_and_conflicting_measure_preserved(self):
        p = packet()
        for title in ("Termo acero 1 L", "Termo acero 500 ml 2 piezas",
                      "Termo acero inoxidable 500 ml"):
            plan = choose_deterministic(p, [reference(p, title)], now=NOW, enabled=True)
            self.assertEqual(plan["candidate"], "termo acero 500 ml")

    def test_disabled_stale_and_unbound_fail_closed(self):
        p = ambiguous()
        r = reference(p, "Cepillo para vasos con ventosa")
        with self.assertRaises(ValueError):
            choose_deterministic(p, [r], now=NOW)
        with self.assertRaises(ValueError):
            choose_deterministic(p, [r], now=NOW+86401, enabled=True)
        r["observation_digest"] = "0"*64
        with self.assertRaises(ValueError):
            choose_deterministic(p, [r], now=NOW, enabled=True)

    def test_worker_preserves_reservation_and_one_search(self):
        p = ambiguous()
        events = []
        def claim(*args):
            events.append("claim")
            return {"attempt_id":"a"*64,"snapshot":p}
        def planner(s,n):
            events.append("deterministic-plan")
            return choose_deterministic(s, [reference(s,"Cepillo para vasos con ventosa")],
                                        now=n, enabled=True)
        def search(**kwargs):
            events.append("search")
            self.assertIn("cepillo para vasos con ventosa", kwargs["searchQuery"])
            return {"results":[]}
        def finish(*args):
            events.append("finish")
            self.assertEqual(args[2:], ("completed",0,0))
        result = run_once(p["identity"],p["request_id"],claim=claim,finish=finish,invoke=search,
                          clock=lambda:NOW,planner=planner,planner_strategy="grounded-deterministic-v1")
        self.assertEqual(events, ["claim","deterministic-plan","search","finish"])
        self.assertEqual(result["query_strategy"], "grounded-deterministic-v1")
        self.assertFalse(result["commercial_authorized"])
        self.assertFalse(result["coverage_verified"])

    def test_strategy_without_planner_never_searches(self):
        from intelligence.agentcore_discovery import discover
        invoke = Mock()
        with self.assertRaises(ValueError):
            discover(packet(),now=NOW,invoke=invoke,enabled=True,
                     planner_strategy="grounded-deterministic-v1")
        invoke.assert_not_called()

class ComparativeFixtureTests(unittest.TestCase):
    def test_same_search_fixture_grounded_modes(self):
        """Scripted baseline, not a real model or search provider measurement."""
        p = ambiguous()
        a = reference(p, "Cepillo para vasos con ventosa")
        b = reference(p, "Cepillo para copas con ventosa")
        normal = packet()
        cases = [
            ("no-references", p, [], 0, "limpia vaso", 0),
            ("single-alias", p, [a], 1, "cepillo para vasos con ventosa", 1),
            ("duplicate-alias", p, [a,a], 1, "cepillo para vasos con ventosa", 1),
            ("ambiguous-alias", p, [a,b], 0, "limpia vaso", 1),
            ("ambiguous-reversed", p, [b,a], 0, "limpia vaso", 1),
            ("irrelevant-reference", p, [reference(p,"Termo acero 500 ml")], 0, "limpia vaso", 0),
            ("measurement-conflict", normal, [reference(normal,"Termo acero 1 L")], 0, "termo acero 500 ml", 0),
        ]
        totals = {"cases":0,"matching_queries":0,"matching_reference_sets":0,
                  "scripted_model_calls":0,"deterministic_model_calls":0,
                  "baseline_search_calls":0,"deterministic_search_calls":0}
        for name, snapshot, refs, selected, expected, calls in cases:
            with self.subTest(case=name):
                title = "Cepillo para vasos con ventosa" if snapshot is p else "Termo acero 500 ml"
                fixture = {"results":[{"title":title,"url":"https://www.falabella.com.co/product/1"},
                                      {"title":title,"url":"https://mercadolibre.com.co/product/2"}]}
                model = Mock(return_value=response(json.dumps({"selected":selected})))
                baseline_search = Mock(return_value=fixture)
                deterministic_search = Mock(return_value=fixture)
                finish = Mock()
                def claim(*args):
                    return {"attempt_id":"a"*64,"snapshot":snapshot}
                legacy = run_once(snapshot["identity"],snapshot["request_id"],claim=claim,finish=finish,
                                  invoke=baseline_search,clock=lambda:NOW,
                                  planner=lambda s,n:choose(s,refs,now=n,converse=model,enabled=True))
                new = run_once(snapshot["identity"],snapshot["request_id"],claim=claim,finish=finish,
                               invoke=deterministic_search,clock=lambda:NOW,
                               planner=lambda s,n:choose_deterministic(s,refs,now=n,enabled=True),
                               planner_strategy="grounded-deterministic-v1")
                self.assertEqual(model.call_count,calls)
                baseline_search.assert_called_once()
                deterministic_search.assert_called_once()
                self.assertEqual(baseline_search.call_args.kwargs,deterministic_search.call_args.kwargs)
                self.assertEqual(deterministic_search.call_args.kwargs["searchQuery"],expected+" precio Colombia COP")
                self.assertEqual(legacy["references"],new["references"])
                self.assertEqual(len(new["references"]),1)
                self.assertFalse(new["commercial_authorized"])
                self.assertFalse(new["coverage_verified"])
                self.assertEqual(finish.call_count,2)
                totals["cases"]+=1
                totals["matching_queries"]+=1
                totals["matching_reference_sets"]+=1
                totals["scripted_model_calls"]+=model.call_count
                totals["baseline_search_calls"]+=baseline_search.call_count
                totals["deterministic_search_calls"]+=deterministic_search.call_count
        self.assertEqual(totals,{"cases":7,"matching_queries":7,"matching_reference_sets":7,
                                 "scripted_model_calls":4,"deterministic_model_calls":0,
                                 "baseline_search_calls":7,"deterministic_search_calls":7})
        print("ACQUISITION_COMPARATIVE_FIXTURE "+json.dumps(totals,sort_keys=True))

    def test_ambiguous_scripted_choice_not_assumed_equivalent(self):
        p=ambiguous()
        refs=[reference(p,"Cepillo para vasos con ventosa"),reference(p,"Cepillo para copas con ventosa")]
        model=Mock(return_value=response('{"selected":1}'))
        old=choose(p,refs,now=NOW,converse=model,enabled=True)
        new=choose_deterministic(p,refs,now=NOW,enabled=True)
        self.assertNotEqual(old["candidate"],new["candidate"])
        self.assertEqual(new["selected"],0)
        self.assertFalse(new["commercial_authorized"])

import json
import unittest
from unittest.mock import Mock
from test_observed_market import packet, NOW, AT
from intelligence.observed_market import canonical, digest
from intelligence.grounded_query import choose, verify_plan, MODEL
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
                     [reference(p,"Batería inalámbrica para taladro")]):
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

import json
import unittest
from intelligence.semantic_relevance_review import collect, encode, label_template, score, METHODS
from test_international_product_match import row, query, NOW
from test_international_semantic_match import FakeEncoder


class RelevanceReviewTests(unittest.TestCase):
    def fixture(self):
        rows = [row(1,"Bomba de vacío eléctrica portátil"),
                row(2,"Mini aspiradora para bolsas"),
                row(3,"Organizador zapatos")]
        export = encode(dict(schema="bakata-visible-catalog-export-v1", exported_at=NOW,
            rows=rows, coverage_verified=False, commercial_authorized=False,
            dispatch_authorized=False))
        cases = encode([dict(language="en",query=query())])
        packet = collect(export,cases,FakeEncoder,now=NOW)
        return rows, packet

    def test_pool_and_partial_judgments(self):
        rows, packet = self.fixture()
        case = packet["cases"][0]
        self.assertEqual(set(case["rankings"]),set(METHODS))
        self.assertEqual(len(case["pool"]),2)
        raw = encode(packet)
        labels = label_template(raw)
        for j in labels["judgments"]:
            if j["identity"] == rows[0]["identity"]:
                j["label"] = "relevant"
        result = score(raw,encode(labels))
        m = result["groups"]["en"]["methods"]["hybrid-0.75"]["5"]
        self.assertEqual((m["relevant"],m["irrelevant"],m["unknown"]),(1,0,1))
        self.assertEqual(m["judged_coverage"],.5)
        self.assertEqual(m["precision_among_judged"],1)
        self.assertEqual(m["precision_lower_bound"],.5)
        self.assertEqual(m["precision_upper_bound"],1)
        self.assertEqual(m["known_pool_recall_macro"],1)
        self.assertIsNone(result["threshold_selected"])
        self.assertFalse(result["absolute_recall_verified"])
        self.assertFalse(result["commercial_authorized"])

    def test_unknown_is_not_negative_and_exact_bytes_binding(self):
        _,packet = self.fixture()
        raw=encode(packet)
        labels=label_template(raw)
        m=score(raw,encode(labels))["groups"]["all"]["methods"]["hybrid-0.75"]["5"]
        self.assertIsNone(m["precision_among_judged"])
        self.assertIsNone(m["known_pool_recall_macro"])
        self.assertEqual(m["irrelevant"],0)
        with self.assertRaises(ValueError):
            score(raw+b"\n",encode(labels))
        labels["judgments"].append(labels["judgments"][0])
        with self.assertRaises(ValueError):
            score(raw,encode(labels))

    def test_invalid_pool_and_case(self):
        _,packet=self.fixture()
        packet["cases"][0]["rankings"]["lexical"].append("0"*64)
        with self.assertRaises(ValueError):
            label_template(encode(packet))
        with self.assertRaises(ValueError):
            collect(b"{}",encode([dict(language="xx",query=query())]),FakeEncoder,now=NOW)

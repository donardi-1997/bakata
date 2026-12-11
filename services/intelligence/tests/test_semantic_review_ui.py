import hashlib
import json
import unittest

from intelligence.semantic_review_ui import blind_data, render
from intelligence.semantic_relevance_review import encode, score
from test_semantic_relevance_review import RelevanceReviewTests


class BlindReviewTests(unittest.TestCase):
    def packet(self):
        _, packet = RelevanceReviewTests().fixture()
        return packet

    def test_blind_projection_and_judgment_compatibility(self):
        raw = encode(self.packet())
        data = blind_data(raw)
        self.assertEqual(set(data), {"packet_sha256", "pairs"})
        self.assertEqual(data["packet_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(len(data["pairs"]), 2)
        for pair in data["pairs"]:
            self.assertNotIn("rankings", pair)
            self.assertNotIn("cosine", pair)
        pair = data["pairs"][0]
        labels = dict(schema="bakata-semantic-judgments-v1",
                      packet_sha256=data["packet_sha256"],
                      judgments=[dict(query_ref=pair["query_ref"],
                                      identity=pair["identity"],label="uncertain")])
        report = score(raw, encode(labels))
        self.assertEqual(report["groups"]["all"]["unknown"], 2)
        self.assertFalse(report["commercial_authorized"])

    def test_injected_title_is_data_not_markup(self):
        packet = self.packet()
        packet["cases"][0]["pool"][0]["title"] = '</script><img src=x onerror=alert(1)>'
        page = render(encode(packet))
        self.assertNotIn("</script><img", page)
        self.assertIn(r"\u003c/script\u003e", page)
        self.assertIn("connect-src", page)
        self.assertNotIn('"rankings"', page)
        self.assertNotIn('"hybrid-0.75"', page)

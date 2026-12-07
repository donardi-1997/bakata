import json
import unittest

import test_observed_market as fixture
from intelligence.observed_cost_handoff import consume, MAX_PACKET, MAX_AGE, SCHEMA
from intelligence.observed_market import digest

NOW = fixture.NOW


def packet():
    snapshot = fixture.packet()
    review = fixture.ObservedEconomicsTests().review(snapshot)
    revision = "a"*64
    review.update(review_ref=revision, reviewer_ref="wp-user-1")
    payload = json.dumps(review, ensure_ascii=True, separators=(",", ":"))
    return dict(schema=SCHEMA, exported_at=NOW, snapshot=snapshot, revision_id=revision,
                review_payload=payload, review_payload_sha256=digest(payload),
                commercial_authorized=False, dispatch_authorized=False, spend_authorized=False)


def encode(data):
    return json.dumps(data, separators=(",", ":")).encode("utf-8")


def change_review(data, **updates):
    review = json.loads(data["review_payload"])
    review.update(updates)
    data["review_payload"] = json.dumps(review, separators=(",", ":"))
    data["review_payload_sha256"] = digest(data["review_payload"])


class HandoffTests(unittest.TestCase):
    def test_calculation_and_no_claims(self):
        data = packet()
        raw = encode(data)
        result = consume(raw, now=NOW)
        self.assertEqual(result["unit"]["contribution_minor"], 5_440_500)
        self.assertEqual(result["revision_id"], data["revision_id"])
        self.assertEqual(result["handoff_sha256"], digest(raw.decode("utf-8")))
        self.assertNotIn("variant_ref", result["unit"])
        for key in ("transport_verified", "live_revision_verified", "commercial_authorized",
                    "dispatch_authorized", "spend_authorized"):
            self.assertIs(result[key], False)
        self.assertIs(result["unit"]["cost_evidence_authenticated"], False)
        self.assertEqual(consume(raw, now=NOW+MAX_AGE)["unit"]["status"], "scenario-prepared")

    def test_fail_closed(self):
        for key, value in (("schema", "unknown"), ("revision_id", "b"*64),
                           ("review_payload_sha256", "0"*64), ("review_payload", "{}"),
                           ("exported_at", NOW+1), ("exported_at", True),
                           ("commercial_authorized", True), ("dispatch_authorized", 0),
                           ("spend_authorized", None), ("metric", 99)):
            data = packet()
            data[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                consume(encode(data), now=NOW)
        with self.assertRaises(ValueError):
            consume(encode(packet()), now=NOW+MAX_AGE+1)
        for raw in (b"", b"x"*(MAX_PACKET+1), b'{"schema":1,"schema":2}', b'{"schema":NaN}'):
            with self.assertRaises(ValueError):
                consume(raw, now=NOW)
        data = packet()
        data["snapshot"]["payload"] = "{}"
        with self.assertRaises(ValueError):
            consume(encode(data), now=NOW)
        for updates in (dict(reviewer_ref="client-spoof"), dict(identity="b"*64),
                        dict(observation_digest="b"*64), dict(reviewed_at=NOW+1),
                        dict(valid_until=NOW), dict(review_ref="b"*64)):
            data = packet()
            change_review(data, **updates)
            with self.assertRaises(ValueError):
                consume(encode(data), now=NOW)

    def test_unknown_cost_stays_unknown(self):
        data = packet()
        review = json.loads(data["review_payload"])
        review["inputs"]["shipping_minor"] = dict(value=None, evidence_ref=None)
        change_review(data, inputs=review["inputs"])
        result = consume(encode(data), now=NOW)["unit"]
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["missing_inputs"], ["shipping_minor"])
        self.assertIsNone(result["contribution_minor"])
        self.assertIsNone(result["unit_break_even_ad_cost_minor"])


    def test_signed_return_is_calculated_and_scoped(self):
        import hashlib
        import hmac
        from intelligence.observed_cost_return import sign, DOMAIN
        key = bytes(range(32))
        result = sign(encode(packet()), now=NOW, key=key)
        self.assertEqual(set(result), {"payload", "mac"})
        self.assertEqual(result["mac"], hmac.new(key, DOMAIN+result["payload"].encode(), hashlib.sha256).hexdigest())
        v = json.loads(result["payload"])
        self.assertEqual(v["schema"], "bakata-observed-cost-return-v1")
        self.assertEqual(v["contribution_minor"], 5_440_500)
        self.assertEqual(v["revision_id"], "a"*64)
        self.assertNotIn("review_payload", v)
        self.assertNotIn("reviewer_ref", v)
        self.assertFalse(v["commercial_authorized"])
        self.assertFalse(v["dispatch_authorized"])
        self.assertFalse(v["spend_authorized"])
        for bad in (b"", b"short", "a"*32):
            with self.assertRaises(ValueError):
                sign(encode(packet()), now=NOW, key=bad)
        with self.assertRaises(ValueError):
            sign(encode(packet()), now=NOW+MAX_AGE+1, key=key)

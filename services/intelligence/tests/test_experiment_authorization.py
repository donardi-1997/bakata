import copy
import hashlib
import json
import unittest
from unittest import mock

from intelligence import experiment_authorization as auth

TODAY = "2026-12-16"
AUTHORIZED = "2026-12-16"
EXPIRES = "2026-12-31"
CHECKPOINTS = ["2026-12-20", "2026-12-27"]


# All values below are synthetic placeholders, not Bakatá results or real hashes.
def document(**changes):
    data = {"schema": auth.SCHEMA, "pre_registration_sha256": "a" * 64,
            "authorized_on": AUTHORIZED, "operator_ref": "operator-synthetic-1",
            "authorized_direct_spend_minor": 400000,
            "authorized_loss_minor": 150000,
            "channel_ref": "channel-synthetic-1", "expires_on": EXPIRES,
            "checkpoints": list(CHECKPOINTS),
            "attestation_ref": "attestation-synthetic-1",
            "evidence_authenticated": False, "spend_authorized": False,
            "execution_authorized": False, "commercial_authorized": False}
    data.update(changes)
    return data


def canonical_digest(result):
    body = {key: value for key, value in result.items() if key != auth.DIGEST_FIELD}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True, allow_nan=False).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


class ExperimentAuthorizationTests(unittest.TestCase):
    def test_valid_document_normalizes_and_returns_digest(self):
        result = auth.report(document(), today=TODAY)
        self.assertEqual(set(result), set(auth.DOCUMENT_FIELDS) | {auth.DIGEST_FIELD})
        self.assertEqual(result["schema"], auth.SCHEMA)
        self.assertEqual(result["authorized_on"], AUTHORIZED)
        self.assertEqual(result["expires_on"], EXPIRES)
        self.assertEqual(result["checkpoints"], CHECKPOINTS)
        self.assertEqual(result["channel_ref"], "channel-synthetic-1")
        for flag in auth.AUTHORIZATION_FIELDS:
            self.assertIs(result[flag], False)
        self.assertRegex(result[auth.DIGEST_FIELD], r"^[0-9a-f]{64}$")
        # The attestation window is independent from today once authorized.
        auth.report(document(expires_on="2026-12-17", checkpoints=["2026-12-17"]),
                    today="2026-12-20")

    def test_exact_shape_schema_and_size(self):
        with self.assertRaises(ValueError):
            auth.report(document(extra="x"), today=TODAY)
        missing = document()
        del missing["checkpoints"]
        with self.assertRaises(ValueError):
            auth.report(missing, today=TODAY)
        with self.assertRaises(ValueError):
            auth.report(document(schema="bakata-other-v1"), today=TODAY)
        for value in ([], None, "document", 7, ()):
            with self.subTest(value=value), self.assertRaises(ValueError):
                auth.report(value, today=TODAY)
        result = auth.report(document(), today=TODAY)
        body = {key: value for key, value in result.items() if key != auth.DIGEST_FIELD}
        size = len(json.dumps(body, sort_keys=True, separators=(",", ":"),
                              ensure_ascii=True).encode("ascii"))
        with mock.patch.object(auth, "MAX_DOCUMENT_BYTES", size):
            auth.report(document(), today=TODAY)
        with mock.patch.object(auth, "MAX_DOCUMENT_BYTES", size - 1):
            with self.assertRaises(ValueError):
                auth.report(document(), today=TODAY)

    def test_dates_are_canonical_and_ordered(self):
        rejected = (
            document(authorized_on="2026-12-17"),  # future
            document(authorized_on="2026-02-30"),
            document(authorized_on="2026-1-01"),
            document(authorized_on="20261216"),
            document(authorized_on=20261216),
            document(expires_on=AUTHORIZED),  # not strictly after
            document(expires_on="2026-12-15"),
            document(expires_on="2026-02-30"),
            document(expires_on="20261231"),
            document(expires_on=None),
        )
        for value in rejected:
            with self.subTest(value=value["authorized_on"],
                              expires=value["expires_on"]), self.assertRaises(ValueError):
                auth.report(value, today=TODAY)
        for today in ("2026-12-15", "2026-02-30", "2026-1-01", "20261216", None):
            with self.subTest(today=today), self.assertRaises(ValueError):
                auth.report(document(), today=today)
        # Boundaries: authorized today, expiring the next day, and an
        # authorization dated before today.
        auth.report(document(authorized_on=TODAY), today=TODAY)
        auth.report(document(authorized_on="2026-12-15", expires_on="2026-12-16",
                             checkpoints=["2026-12-16"]), today=TODAY)

    def test_pre_registration_digest(self):
        for value in ("A" * 64, "a" * 63, "a" * 65, "g" * 64, "a" * 32,
                      7, None, True, b"a" * 64, ["a" * 64]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                auth.report(document(pre_registration_sha256=value), today=TODAY)
        result = auth.report(document(pre_registration_sha256="0" * 64), today=TODAY)
        self.assertEqual(result["pre_registration_sha256"], "0" * 64)

    def test_opaque_references_and_single_channel(self):
        for field in ("operator_ref", "channel_ref", "attestation_ref"):
            for value in ("", "bad ref", "colon:ref", "x" * 129, 7, None, True,
                          ["channel-1"], ["channel-1", "channel-2"],
                          ("channel-1",), {"channel": "channel-1"}):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    auth.report(document(**{field: value}), today=TODAY)
        # Exactly one opaque channel: a single scalar reference.
        result = auth.report(document(channel_ref="channel.2_A-B"), today=TODAY)
        self.assertEqual(result["channel_ref"], "channel.2_A-B")

    def test_bounded_integers_reject_bools(self):
        for key in ("authorized_direct_spend_minor", "authorized_loss_minor"):
            for value in (True, False, "10", 10.0, None, -1, auth.MAX_MINOR + 1,
                          [10]):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    auth.report(document(**{key: value}), today=TODAY)
            auth.report(document(**{key: 0}), today=TODAY)
            auth.report(document(**{key: auth.MAX_MINOR}), today=TODAY)

    def test_checkpoints(self):
        rejected = (
            [], "2026-12-20", None, (CHECKPOINTS[0],), [1], [None],
            ["2026-02-30"], ["2026-12-15"],  # before authorized_on
            ["2027-01-01"],  # after expires_on
            ["2026-12-27", "2026-12-20"],  # unordered
            ["2026-12-20", "2026-12-20"],  # duplicate
            ["2026-12-20", "2026-12-20", "2026-12-27"],
            ["2026-12-17", "2026-12-18", "2026-12-19", "2026-12-20",
             "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24",
             "2026-12-25", "2026-12-26", "2026-12-27"],  # eleven
            [{"email": "synthetic"}],
        )
        for value in rejected:
            with self.subTest(value=value), self.assertRaises(ValueError):
                auth.report(document(checkpoints=value), today=TODAY)
        # Inclusive window boundaries and the full ten-checkpoint allowance.
        auth.report(document(checkpoints=[AUTHORIZED, EXPIRES]), today=TODAY)
        ten = ["2026-12-17", "2026-12-18", "2026-12-19", "2026-12-20",
               "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24",
               "2026-12-25", "2026-12-26"]
        result = auth.report(document(checkpoints=ten), today=TODAY)
        self.assertEqual(result["checkpoints"], ten)

    def test_authorization_flags_are_exactly_false(self):
        for flag in auth.AUTHORIZATION_FIELDS:
            for value in (True, 1, 0, None, "false", [], {}):
                with self.subTest(flag=flag, value=value), self.assertRaises(ValueError):
                    auth.report(document(**{flag: value}), today=TODAY)

    def test_denylist_and_urls(self):
        for key in sorted(auth.DENIED_KEYS):
            with self.subTest(key=key), self.assertRaises(ValueError):
                auth.report(document(**{key: "synthetic"}), today=TODAY)
        with self.assertRaises(ValueError):
            auth.report(document(checkpoints=[{"Account": "synthetic"}]), today=TODAY)
        with self.assertRaises(ValueError):
            auth.report(document(operator_ref={"email": "synthetic"}), today=TODAY)
        for text in ("https://example.invalid", "HTTPS://example.invalid/path",
                     "visita http://example.invalid"):
            for field in ("operator_ref", "channel_ref", "attestation_ref"):
                with self.subTest(text=text, field=field), self.assertRaises(ValueError):
                    auth.report(document(**{field: text}), today=TODAY)
            with self.subTest(text=text, field="checkpoints"), self.assertRaises(ValueError):
                auth.report(document(checkpoints=[text]), today=TODAY)
        # Plain words that merely start with "http" are not URLs.
        auth.report(document(channel_ref="http-synthetic"), today=TODAY)

    def test_deeply_nested_input_is_rejected(self):
        nested = "synthetic"
        for _ in range(2000):
            nested = [nested]
        with self.assertRaises(ValueError):
            auth.report(document(checkpoints=nested), today=TODAY)

    def test_digest_is_deterministic_and_canonical(self):
        first = auth.report(document(), today=TODAY)
        second = auth.report(document(), today=TODAY)
        self.assertEqual(first, second)
        shuffled = dict(reversed(list(document().items())))
        third = auth.report(shuffled, today=TODAY)
        self.assertEqual(first[auth.DIGEST_FIELD], third[auth.DIGEST_FIELD])
        self.assertEqual(first[auth.DIGEST_FIELD], canonical_digest(first))
        changed = auth.report(document(operator_ref="operator-synthetic-2"), today=TODAY)
        self.assertNotEqual(first[auth.DIGEST_FIELD], changed[auth.DIGEST_FIELD])
        changed = auth.report(document(checkpoints=["2026-12-21"]), today=TODAY)
        self.assertNotEqual(first[auth.DIGEST_FIELD], changed[auth.DIGEST_FIELD])

    def test_report_does_not_mutate_input(self):
        original = document()
        snapshot = copy.deepcopy(original)
        auth.report(original, today=TODAY)
        self.assertEqual(original, snapshot)

    def test_today_is_keyword_only(self):
        with self.assertRaises(TypeError):
            auth.report(document(), TODAY)


if __name__ == "__main__":
    unittest.main()

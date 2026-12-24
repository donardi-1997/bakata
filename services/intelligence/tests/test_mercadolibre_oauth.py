import copy
import hashlib
import json
import unittest
from datetime import datetime, timezone
from unittest import mock

from intelligence import mercadolibre_oauth as ml

TODAY = "2026-12-16"
REQUESTED = "2026-12-15"


def epoch(iso_day):
    return int(datetime.fromisoformat(iso_day).replace(tzinfo=timezone.utc).timestamp())


# All values below are synthetic placeholders, not Bakatá results or real tokens.
def request(**changes):
    data = {
        "schema": ml.SCHEMA,
        "app_ref": "ml-app-synthetic-1",
        "redirect_ref": "redirect-synthetic-1",
        "requested_on": REQUESTED,
        "state": "a" * 64,
        "scopes": ["read", "offline_access"],
        "authorization_endpoint_ref": ml.AUTHORIZATION_ENDPOINT_REF,
        "network_authorized": False,
        "spend_authorized": False,
        "commercial_authorized": False,
        "execution_authorized": False,
    }
    data.update(changes)
    return data


ISSUED = epoch(TODAY)
EXPIRES = ISSUED + 6 * 3600


def token(**changes):
    data = {
        "schema": ml.TOKEN_SCHEMA,
        "app_ref": "ml-app-synthetic-1",
        "user_ref": "ml-user-synthetic-1",
        "access_token_ref": "sm.bakata.ml.access.1",
        "refresh_token_ref": "sm.bakata.ml.refresh.1",
        "token_type": "bearer",
        "issued_at": ISSUED,
        "expires_at": EXPIRES,
        "scopes": ["read", "offline_access"],
        "site": "MCO",
        "network_authorized": False,
        "spend_authorized": False,
        "commercial_authorized": False,
        "execution_authorized": False,
    }
    data.update(changes)
    return data


def digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True, allow_nan=False).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


class MercadoLibreOAuthTests(unittest.TestCase):
    def test_endpoint_constants_are_references(self):
        self.assertEqual(ml.AUTHORIZE_ENDPOINT,
                         "https://auth.mercadolibre.com.co/authorization")
        self.assertEqual(ml.AUTHORIZATION_ENDPOINT_REF,
                         "auth.mercadolibre.com.co/authorization")
        self.assertEqual(ml.TOKEN_ENDPOINT_REF, "oauth/token")
        self.assertEqual(ml.API_BASE_REF, "api.mercadolibre.com")
        self.assertEqual(ml.SITE, "MCO")
        self.assertNotIn("://", ml.TOKEN_ENDPOINT_REF)
        self.assertNotIn("://", ml.API_BASE_REF)

    def test_valid_request_normalizes_and_digests(self):
        result = ml.authorization_request(request(scopes=["offline_access", "read"]),
                                          today=TODAY)
        self.assertEqual(set(result), set(ml.REQUEST_FIELDS) | {ml.REQUEST_DIGEST_FIELD})
        self.assertEqual(result["schema"], ml.SCHEMA)
        self.assertEqual(result["requested_on"], REQUESTED)
        self.assertEqual(result["scopes"], ["read", "offline_access"])
        self.assertEqual(result["authorization_endpoint_ref"],
                         ml.AUTHORIZATION_ENDPOINT_REF)
        for flag in ml.AUTHORIZATION_FLAGS:
            self.assertIs(result[flag], False)
        self.assertRegex(result[ml.REQUEST_DIGEST_FIELD], r"^[0-9a-f]{64}$")
        body = {key: value for key, value in result.items()
                if key != ml.REQUEST_DIGEST_FIELD}
        self.assertEqual(result[ml.REQUEST_DIGEST_FIELD], digest(body))

    def test_valid_token_state(self):
        result = ml.token_state(token(scopes=["write", "read"]), today=TODAY)
        expected = set(ml.TOKEN_FIELDS) | set(ml.DERIVED_FIELDS) | {ml.TOKEN_DIGEST_FIELD}
        self.assertEqual(set(result), expected)
        self.assertEqual(result["schema"], ml.TOKEN_SCHEMA)
        self.assertEqual(result["token_type"], "bearer")
        self.assertEqual(result["site"], "MCO")
        self.assertEqual(result["scopes"], ["read", "write"])
        self.assertEqual(result["expires_in_seconds"], 6 * 3600)
        self.assertIs(result["expired"], False)
        for flag in ml.AUTHORIZATION_FLAGS:
            self.assertIs(result[flag], False)
        self.assertRegex(result[ml.TOKEN_DIGEST_FIELD], r"^[0-9a-f]{64}$")
        body = {key: value for key, value in result.items()
                if key not in (ml.TOKEN_DIGEST_FIELD,) + ml.DERIVED_FIELDS}
        self.assertEqual(result[ml.TOKEN_DIGEST_FIELD], digest(body))

    def test_digests_are_deterministic_and_canonical(self):
        first = ml.authorization_request(request(), today=TODAY)
        second = ml.authorization_request(request(), today=TODAY)
        self.assertEqual(first, second)
        shuffled = dict(reversed(list(request(scopes=["offline_access", "read"]).items())))
        self.assertEqual(first, ml.authorization_request(shuffled, today=TODAY))
        changed = ml.authorization_request(request(state="b" * 64), today=TODAY)
        self.assertNotEqual(first[ml.REQUEST_DIGEST_FIELD],
                            changed[ml.REQUEST_DIGEST_FIELD])

        token_first = ml.token_state(token(), today=TODAY)
        token_second = ml.token_state(token(), today=TODAY)
        self.assertEqual(token_first, token_second)
        token_shuffled = dict(reversed(list(token(scopes=["offline_access", "read"]).items())))
        self.assertEqual(token_first, ml.token_state(token_shuffled, today=TODAY))

    def test_token_digest_does_not_depend_on_today(self):
        today_result = ml.token_state(token(), today=TODAY)
        later_result = ml.token_state(token(), today="2026-12-17")
        self.assertEqual(today_result[ml.TOKEN_DIGEST_FIELD],
                         later_result[ml.TOKEN_DIGEST_FIELD])
        self.assertIs(today_result["expired"], False)
        self.assertIs(later_result["expired"], True)

    def test_state_is_caller_supplied_64_hex(self):
        for value in ("a" * 63, "a" * 65, "g" * 64, "A" * 64, "", "state", 7, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ml.authorization_request(request(state=value), today=TODAY)
        first = ml.authorization_request(request(state="a" * 64), today=TODAY)
        second = ml.authorization_request(request(state="b" * 64), today=TODAY)
        self.assertEqual(first["state"], "a" * 64)
        self.assertEqual(second["state"], "b" * 64)
        self.assertNotEqual(first[ml.REQUEST_DIGEST_FIELD],
                            second[ml.REQUEST_DIGEST_FIELD])

    def test_scope_vocabulary_and_uniqueness(self):
        for value in ([], ["admin"], ["read", "read"], ["read"] * 6, "read", [1], None,
                      ["read", "offline_access", "write", "read"]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ml.authorization_request(request(scopes=value), today=TODAY)
            with self.subTest(value=value), self.assertRaises(ValueError):
                ml.token_state(token(scopes=value), today=TODAY)

    def test_authorization_endpoint_must_be_the_reference(self):
        for value in ("https://auth.mercadolibre.com.co/authorization",
                      "auth.mercadolibre.com.co/token",
                      "auth.mercadolibre.com.coo/authorization", "", None, 7):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ml.authorization_request(request(authorization_endpoint_ref=value),
                                         today=TODAY)

    def test_requested_on_cannot_be_in_the_future(self):
        for value in ("2026-12-17", "2027-01-01", "2026-02-30", "2026-1-01",
                      "20261216", 20261216, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ml.authorization_request(request(requested_on=value), today=TODAY)
        ml.authorization_request(request(requested_on=TODAY), today=TODAY)
        ml.authorization_request(request(requested_on="2025-01-01"), today=TODAY)
        with self.assertRaises(ValueError):
            ml.authorization_request(request(), today="2026-12-14")

    def test_token_lifetime_is_bounded(self):
        base = epoch(TODAY)
        longest = token(issued_at=base, expires_at=base + ml.MAX_TOKEN_LIFETIME_SECONDS)
        self.assertEqual(ml.token_state(longest, today=TODAY)["expires_in_seconds"], 21600)
        shortest = token(issued_at=base, expires_at=base + 1)
        self.assertEqual(ml.token_state(shortest, today=TODAY)["expires_in_seconds"], 1)
        for issued, expires in ((base, base), (base, base - 1),
                                (base, base + ml.MAX_TOKEN_LIFETIME_SECONDS + 1)):
            with self.subTest(issued=issued, expires=expires), self.assertRaises(ValueError):
                ml.token_state(token(issued_at=issued, expires_at=expires), today=TODAY)

    def test_epochs_are_strict_positive_integers(self):
        for value in (True, False, 0, -1, 1.5, "100", None):
            with self.subTest(field="issued_at", value=value), self.assertRaises(ValueError):
                ml.token_state(token(issued_at=value), today=TODAY)
            with self.subTest(field="expires_at", value=value), self.assertRaises(ValueError):
                ml.token_state(token(expires_at=value), today=TODAY)

    def test_real_token_keys_are_rejected(self):
        for key in ("access_token", "refresh_token", "Access_Token"):
            document = token()
            document[key] = "synthetic"
            with self.subTest(key=key), self.assertRaises(ValueError):
                ml.token_state(document, today=TODAY)
        document = request()
        document["refresh_token"] = "synthetic"
        with self.assertRaises(ValueError):
            ml.authorization_request(document, today=TODAY)

    def test_real_token_values_are_rejected(self):
        for value in ("APP_USR-12345678-1234-synthetic", "a" * 32,
                      "0123456789abcdefghij0123456789ABCDEF"):
            with self.subTest(field="access_token_ref", value=value):
                with self.assertRaises(ValueError):
                    ml.token_state(token(access_token_ref=value), today=TODAY)
            with self.subTest(field="refresh_token_ref", value=value):
                with self.assertRaises(ValueError):
                    ml.token_state(token(refresh_token_ref=value), today=TODAY)
        with self.assertRaises(ValueError):
            ml.token_state(token(app_ref="APP_USR-12345678"), today=TODAY)
        ml.token_state(token(access_token_ref="sm.bakata.ml.access.1",
                             refresh_token_ref="secret-manager.bakata.ml.refresh.1"),
                       today=TODAY)

    def test_expired_is_history_not_an_error(self):
        boundary = epoch(TODAY)
        cases = (
            (token(issued_at=boundary - 3600, expires_at=boundary), True),
            (token(issued_at=boundary - 7200, expires_at=boundary - 1), True),
            (token(issued_at=boundary - 60, expires_at=boundary + 1), False),
            (token(), False),
        )
        for document, expected in cases:
            result = ml.token_state(document, today=TODAY)
            self.assertIs(result["expired"], expected)
            self.assertRegex(result[ml.TOKEN_DIGEST_FIELD], r"^[0-9a-f]{64}$")

    def test_refresh_plan_is_pure_and_never_authorizes_network(self):
        fresh = ml.refresh_plan(token(), today=TODAY)
        self.assertEqual(fresh, {"refresh_required": False, "reason": "not_expired",
                                 "keep_user_consent": True, "network_authorized": False})
        stale = ml.refresh_plan(
            token(issued_at=epoch(REQUESTED), expires_at=epoch(REQUESTED) + 3600),
            today=TODAY)
        self.assertEqual(stale, {"refresh_required": True, "reason": "expired",
                                 "keep_user_consent": True, "network_authorized": False})

    def test_refresh_plan_accepts_normalized_state(self):
        normalized = ml.token_state(token(), today=TODAY)
        self.assertFalse(ml.refresh_plan(normalized, today=TODAY)["refresh_required"])
        later = ml.refresh_plan(normalized, today="2026-12-17")
        self.assertTrue(later["refresh_required"])
        self.assertEqual(later["reason"], "expired")
        tampered = dict(normalized, expires_at=normalized["expires_at"] - 1)
        with self.assertRaises(ValueError):
            ml.refresh_plan(tampered, today=TODAY)
        with self.assertRaises(ValueError):
            ml.refresh_plan(dict(token(), extra="x"), today=TODAY)
        with self.assertRaises(ValueError):
            ml.refresh_plan(token(network_authorized=True), today=TODAY)

    def test_authorization_flags_are_exactly_false(self):
        for flag in ml.AUTHORIZATION_FLAGS:
            for value in (True, 1, 0, None, "false"):
                with self.subTest(flag=flag, value=value), self.assertRaises(ValueError):
                    ml.authorization_request(request(**{flag: value}), today=TODAY)
                with self.subTest(flag=flag, value=value), self.assertRaises(ValueError):
                    ml.token_state(token(**{flag: value}), today=TODAY)

    def test_exact_fields(self):
        for document, function in ((request(), ml.authorization_request),
                                   (token(), ml.token_state)):
            with self.subTest(function=function.__name__), self.assertRaises(ValueError):
                function(dict(document, extra="x"), today=TODAY)
            for key in document:
                missing = dict(document)
                del missing[key]
                with self.subTest(function=function.__name__, missing=key):
                    with self.assertRaises(ValueError):
                        function(missing, today=TODAY)
            for value in ([], None, "document", 7):
                with self.subTest(function=function.__name__, value=value):
                    with self.assertRaises(ValueError):
                        function(value, today=TODAY)

    def test_schema_is_exact(self):
        with self.assertRaises(ValueError):
            ml.authorization_request(request(schema=ml.TOKEN_SCHEMA), today=TODAY)
        with self.assertRaises(ValueError):
            ml.token_state(token(schema=ml.SCHEMA), today=TODAY)

    def test_token_type_and_site(self):
        for value in ("Bearer", "mac", "", None):
            with self.subTest(token_type=value), self.assertRaises(ValueError):
                ml.token_state(token(token_type=value), today=TODAY)
        for value in ("MLA", "mco", "MCO ", None):
            with self.subTest(site=value), self.assertRaises(ValueError):
                ml.token_state(token(site=value), today=TODAY)

    def test_opaque_references_reject_urls(self):
        for value in ("https://example.invalid/callback", "http://example.invalid",
                      "a://b", "", "bad ref", "x" * 129, 7, None):
            with self.subTest(field="app_ref", value=value), self.assertRaises(ValueError):
                ml.authorization_request(request(app_ref=value), today=TODAY)
            with self.subTest(field="redirect_ref", value=value), self.assertRaises(ValueError):
                ml.authorization_request(request(redirect_ref=value), today=TODAY)
            with self.subTest(field="user_ref", value=value), self.assertRaises(ValueError):
                ml.token_state(token(user_ref=value), today=TODAY)

    def test_document_size_limit(self):
        with mock.patch.object(ml, "MAX_DOCUMENT_BYTES", 10):
            with self.assertRaises(ValueError):
                ml.authorization_request(request(), today=TODAY)
            with self.assertRaises(ValueError):
                ml.token_state(token(), today=TODAY)

    def test_inputs_are_not_mutated(self):
        for document, function in ((request(), ml.authorization_request),
                                   (token(), ml.token_state)):
            snapshot = copy.deepcopy(document)
            function(document, today=TODAY)
            self.assertEqual(document, snapshot)

    def test_today_is_keyword_only_and_valid(self):
        with self.assertRaises(TypeError):
            ml.authorization_request(request(), TODAY)
        with self.assertRaises(TypeError):
            ml.token_state(token(), TODAY)
        with self.assertRaises(TypeError):
            ml.refresh_plan(token(), TODAY)
        for value in (20261216, None, "2026-02-30", "2026-1-01"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ml.token_state(token(), today=value)


if __name__ == "__main__":
    unittest.main()

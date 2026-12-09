import base64
import datetime as dt
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))
sys.path.insert(0, str(ROOT / "scripts"))
import github_app  # noqa: E402
import portal  # noqa: E402

# Synthetic 2048-bit RSA key generated for these tests only. Never a real secret.
TEST_PEM = """-----BEGIN PRIVATE KEY-----
MIIEvgIBADANBgkqhkiG9w0BAQEFAASCBKgwggSkAgEAAoIBAQCosz3F6uvi817D
7CtIzQG06EkuhfZQD8U2hqHmBjVYOlyS/ADxfxeLKC2mzMa31gG7CBAqCx3m+1fs
x1n7KT9cxn1zeeX1SdtmWW2V02UYA37Ut2YF0NEPggnhUMRcYhFQLpvyuvVagGqJ
v+2+cnJeDGD6ysic5EaAz/OEKWNu4VJ8uq09JwSrE9zSzHDQ3IlbJE26vDSVhn6A
rmBr+/AWMVSZmdIbnn7Z1IE3UvG7z+8GkqpepjM+MsTrdRc6UDgJQRQqI4yCUG+h
K8uAqQ5Vr2AU0a9EwgIeOFiUBOskqGaujOBpUxZQJQG36ODr7k0UD5EAqYbfxc8t
YaYKbJNXAgMBAAECggEANAx5NqMwfCkSR+iJwkBeEm7IhW4XfMQg2J3ZPZsUwk/f
WAogUGIh5XFUBG6RsQ56IjZupkofw7AwhIFNJcyoG/uxoPsvE+rhokZdJSi/vBT4
ALFE7O5sUhiQ6897hfVL2i1HODCummmcdTueInA1EQdItJf0JVPY3M1MGK6cWwzx
Fl6yYj/UjdOj0XL8srms4g7tde5ghr8rU24UBRZ9in7fYfICDnNA/Eav9rgFoqEc
ByCs2EESDauamA81Ll5KdT6eHFbkIWJenjcJGKVngrFKHPxxAtEW7duUh3DTOJ0g
1IqrI5fYWNXR+BAQFMw9QwDmlBxfUfRWSPApEwrUIQKBgQDkLgUq/QibEgbIIaTl
vbyw97A7uwgrQEGq9Ks8StVSyNCFV5b+Cb9n0jCbBCQuEsAWOigYDP2OHCzNIY0r
Rqo04UQ8ePFtM4KV4b7QlhuNXX4s90ldJgu3FGnLety6B3r8fL+AwuMf7VCqB/Jl
d1v7scCsM1DmbkiiPqAb0qh+owKBgQC9RLwvIikp+Cfzjsh1lJabns8u2rxpfWHE
kwirDYUuoo3onp6OLUCvn3jMjoruEMtlBpibOGoSYrlXghJLSty/MwOjCWcwrMQG
nChEM1h6iWAVtrHsiiZYBCdZQJc31M3iTGVoYfshRaG2+TeoalZukF2pVaO8xh4d
n1EjRVbnvQKBgQCbyrgIk97uUa6DskTt/0/33AVdouN+9E5htM+9SLLB5Q5KHHWh
WXJwJli9XmR9eJviES8SzLvJ7X7BR+kk5QiNNkjqqQDduE+umgU4UWTabj0Z4nUa
vkE9bRiWr3pJIZZdEaeG+IkuYU+z590eXhJVlRWh/R99VUsOS4fxtzEH1QKBgQCp
WmSMRCPTIvIUk9E4rIDqtHosMZrfRUqDCxF5hPqDlP4nhC7ZhxJXUvlTB8S2ah6k
wfcxBJSc6OtwqrlV16GYD7yUWKiVvDEWvQmmpM7prhxksXmY7rCKlwTibtIgKfEj
KTqf4PRFfDnMMEkmEChQfCrihvegxSFTXifKyJOPfQKBgCUmcw7dsCxv9txNQXbZ
Xqp7KnJsKVZRc3YP19LeRstxEJPMxlM0XIH63gL5NuSmXn0AX2kf6A3WMK5GcaYP
FavFiUhon/QPay0SFA9gspHp1s1iz+dDUWtvmJNkb+UOjoDrODvcHTzp5eqtqzUd
/qGZBz6ST7LpRmCNsTFuOVYn
-----END PRIVATE KEY-----
"""
TEST_MESSAGE = b"bakata-test-message"
# Same synthetic key in PKCS#1 form (openssl rsa -traditional): the format
# GitHub App keys commonly use. Never a real secret.
TEST_PEM_PKCS1 = """-----BEGIN RSA PRIVATE KEY-----
MIIEpAIBAAKCAQEAqLM9xerr4vNew+wrSM0BtOhJLoX2UA/FNoah5gY1WDpckvwA
8X8XiygtpszGt9YBuwgQKgsd5vtX7MdZ+yk/XMZ9c3nl9UnbZlltldNlGAN+1Ldm
BdDRD4IJ4VDEXGIRUC6b8rr1WoBqib/tvnJyXgxg+srInORGgM/zhCljbuFSfLqt
PScEqxPc0sxw0NyJWyRNurw0lYZ+gK5ga/vwFjFUmZnSG55+2dSBN1Lxu8/vBpKq
XqYzPjLE63UXOlA4CUEUKiOMglBvoSvLgKkOVa9gFNGvRMICHjhYlATrJKhmrozg
aVMWUCUBt+jg6+5NFA+RAKmG38XPLWGmCmyTVwIDAQABAoIBADQMeTajMHwpEkfo
icJAXhJuyIVuF3zEINid2T2bFMJP31gKIFBiIeVxVARukbEOeiI2bqZKH8OwMISB
TSXMqBv7saD7LxPq4aJGXSUov7wU+ACxROzubFIYkOvPe4X1S9otRzgwrpppnHU7
niJwNREHSLSX9CVT2NzNTBiunFsM8RZesmI/1I3To9Fy/LK5rOIO7XXuYIa/K1Nu
FAUWfYp+32HyAg5zQPxGr/a4BaKhHAcgrNhBEg2rmpgPNS5eSnU+nhxW5CFiXp43
CRilZ4KxShz8cQLRFu3blIdw0zidINSKqyOX2FjV0fgQEBTMPUMA5pQcX1H0Vkjw
KRMK1CECgYEA5C4FKv0ImxIGyCGk5b28sPewO7sIK0BBqvSrPErVUsjQhVeW/gm/
Z9IwmwQkLhLAFjooGAz9jhwszSGNK0aqNOFEPHjxbTOCleG+0JYbjV1+LPdJXSYL
txRpy3rcugd6/Hy/gMLjH+1QqgfyZXdb+7HArDNQ5m5Ioj6gG9KofqMCgYEAvUS8
LyIpKfgn847IdZSWm57PLtq8aX1hxJMIqw2FLqKN6J6eji1Ar594zI6K7hDLZQaY
mzhqEmK5V4ISS0rcvzMDowlnMKzEBpwoRDNYeolgFbax7IomWAQnWUCXN9TN4kxl
aGH7IUWhtvk3qGpWbpBdqVWjvMYeHZ9RI0VW570CgYEAm8q4CJPe7lGug7JE7f9P
99wFXaLjfvROYbTPvUiyweUOShx1oVlycCZYvV5kfXib4hEvEsy7ye1+wUfpJOUI
jTZI6qkA3bhPrpoFOFFk2m49GeJ1Gr5BPW0Ylq96SSGWXRGnhviJLmFPs+fdHl4S
VZUVof0ffVVLDkuH8bcxB9UCgYEAqVpkjEQj0yLyFJPROKyA6rR6LDGa30VKgwsR
eYT6g5T+J4Qu2YcSV1L5UwfEtmoepMH3MQSUnOjrcKq5VdehmA+8lFiolbwxFr0J
pqTO6a4cZLF5mO6wipcE4m7SICnxIyk6n+D0RXw5zDBJJhAoUHwq4ob3oMUhU14n
ysiTj30CgYAlJnMO3bAsb/bcTUF22V6qeypybClWUXN2D9fS3kbLcRCTzMZTNFyB
+t4C+Tbkpl59AF9pH+gN1jCuRnGmDxWrxYlIaJ/0D2stEhQPYLKR6dbNYs/nQ1Fr
b5iTZG/lDo6A6zg73B086eXqras1Hf6hmQc+kk+y6UZgjbExbjlWJw==
-----END RSA PRIVATE KEY-----
"""
# openssl dgst -sha256 -sign (OpenSSL 3.0.13), deterministic PKCS#1 v1.5.
TEST_SIGNATURE = ("lfvTpdQYZ/93X2MtCVenx2JZ3PEg2x0d/XGpN/1udPo6LBkjcXB3jbYoTTukrk4uhmVN0bn9nmXecDtBVDmt41"
                  "nigRNJ/zKdMCyb6y4zFNVL9NfaK8AGzcphhROyAFlEHz4CneBAN6RAY2zd8nggIXRFG9h52xsXp2kXbXqTj4y"
                  "/0032YxIBHHennjioyF2woS5c6Va3aeouK8tiBvhiBvZMNsotrYhu+UsL7kDyN+ddk0yB79pdkt4BnKfti/"
                  "Y+wazBV95HpayZRkWbOJALeuZDui/bdtyAcTzh32LrjYjMndZLJYWeRiaxjOGHiIFnDBJcsgTw+pa0VSh12W"
                  "dFfg==")
NOW = 1_800_000_000


def key():
    return github_app.parse_private_key(TEST_PEM)


def token_payload(**overrides):
    row = {"token": "ghs_" + "a" * 36,
           "expires_at": "2030-01-01T00:00:00Z",
           "permissions": {"actions": "read", "contents": "read", "deployments": "read", "metadata": "read"},
           "repository_selection": "selected",
           "repositories": [{"full_name": github_app.REPOSITORY}]}
    row.update(overrides)
    return row


class SigningTests(unittest.TestCase):
    def test_known_answer_pkcs1_sha256(self):
        signature = github_app.sign_rs256(key(), TEST_MESSAGE)
        self.assertEqual(base64.b64encode(signature).decode(), TEST_SIGNATURE)

    def test_pkcs1_and_pkcs8_are_the_same_key(self):
        self.assertEqual(github_app.parse_private_key(TEST_PEM_PKCS1), key())
        self.assertEqual(
            base64.b64encode(github_app.sign_rs256(github_app.parse_private_key(TEST_PEM_PKCS1),
                                                   TEST_MESSAGE)).decode(),
            TEST_SIGNATURE)

    def test_invalid_keys_are_rejected(self):
        for pem in ("", "not a pem", TEST_PEM.split("-----END")[0],
                    TEST_PEM.replace("BEGIN PRIVATE KEY", "BEGIN PUBLIC KEY")):
            with self.assertRaises(ValueError):
                github_app.parse_private_key(pem)

    def test_jwt_bounds_and_claims(self):
        value = github_app.jwt("6122381", key(), NOW)
        header, payload, signature = value.split(".")
        self.assertEqual(json.loads(base64.urlsafe_b64decode(header + "==")),
                         {"alg": "RS256", "typ": "JWT"})
        claims = json.loads(base64.urlsafe_b64decode(payload + "=="))
        self.assertEqual(claims, {"iat": NOW - 60, "exp": NOW + 540, "iss": "6122381"})
        expected = base64.urlsafe_b64encode(
            github_app.sign_rs256(key(), f"{header}.{payload}".encode())).rstrip(b"=").decode()
        self.assertEqual(signature, expected)
        for bad in ("", "abc", "1" * 13):
            with self.assertRaises(ValueError):
                github_app.jwt(bad, key(), NOW)
        with self.assertRaises(ValueError):
            github_app.jwt("6122381", key(), 0)


class InstallationTokenTests(unittest.TestCase):
    def mint(self, payload=None, cache=None, now=NOW):
        calls = []
        def fetch(path, method="GET", body=None, authorization=None):
            calls.append({"path": path, "method": method, "body": body,
                          "authorization": authorization})
            return payload if payload is not None else token_payload()
        result = github_app.installation_token(
            fetch, app_id=6122381, installation_id=190603086, pem=TEST_PEM,
            now=now, cache=cache)
        return result, calls

    def test_positive_mint_and_memory_cache(self):
        cache = {}
        result, calls = self.mint(cache=cache)
        self.assertEqual(result["source"], "minted")
        self.assertEqual(calls[0]["path"], "app/installations/190603086/access_tokens")
        self.assertEqual(calls[0]["method"], "POST")
        self.assertTrue(calls[0]["authorization"].count(".") == 2)
        self.assertEqual(cache["token"], result["token"])
        again, calls = self.mint(cache=cache)
        self.assertEqual(again["source"], "cache")
        self.assertEqual(len(calls), 0)  # no second network call

    def test_opaque_token_formats(self):
        # GitHub's stateless installation tokens are long ghs_ JWTs; treat as opaque.
        modern = "ghs_6122381_eyJhbGciOiJSUzI1NiJ9.eyJpc3MiOiI2MTIyMzgxIn0.c2lnbmF0dXJl"
        result, _ = self.mint(payload=token_payload(token=modern))
        self.assertEqual(result["source"], "minted")
        for bad in ("ghs_short", "ghp_" + "a" * 40, "ghs_" + "a" * 36 + "\n",
                    "ghs_" + "a" * 2049):
            with self.assertRaisesRegex(ValueError, "invalid-installation-token"):
                self.mint(payload=token_payload(token=bad))

    def test_permissions_are_reported_without_the_token(self):
        result, _ = self.mint()
        self.assertEqual(result["permissions"], ["actions", "contents", "deployments", "metadata"])
        self.assertNotIn(result["token"], json.dumps(result["permissions"]))

    def test_renewal_before_expiry(self):
        cache = {"token": "ghs_" + "a" * 36, "expires": NOW + 200}
        _, calls = self.mint(cache=cache, now=NOW)
        self.assertEqual(len(calls), 1)  # 200 s left is inside the 300 s renewal window

    def test_write_permissions_are_rejected(self):
        for payload in (token_payload(permissions={"administration": "write"}),
                        token_payload(permissions={"contents": "write"}),
                        token_payload(permissions={"actions": "read", "organization_self_hosted_runners": "read"})):
            with self.assertRaisesRegex(ValueError, "installation-permissions-not-read-only"):
                self.mint(payload=payload)

    def test_other_repository_and_expiry_are_rejected(self):
        for payload, reason in ((token_payload(repositories=[{"full_name": "other/repo"}]),
                                 "installation-repository-mismatch"),
                                (token_payload(expires_at="2020-01-01T00:00:00Z"),
                                 "expired-installation-token"),
                                (token_payload(token="short"), "invalid-installation-token"),
                                (token_payload(token="ghs_" + "a" * 36 + "\n"), "invalid-installation-token")):
            with self.assertRaisesRegex(ValueError, reason):
                self.mint(payload=payload)

    def test_invalid_inputs(self):
        fetch = Mock()
        with self.assertRaises(ValueError):
            github_app.installation_token(fetch, app_id=6122381, installation_id=0,
                                          pem=TEST_PEM, now=NOW)
        with self.assertRaises(ValueError):
            github_app.installation_token(fetch, app_id=6122381, installation_id=190603086,
                                          pem="bad", now=NOW)
        fetch.assert_not_called()


class PortalAuthTests(unittest.TestCase):
    def test_failure_reason_is_fixed_and_non_secret(self):
        import urllib.error
        self.assertEqual(portal.failure_reason(ValueError("invalid-commit")), "github-invalid-commit")
        self.assertEqual(portal.failure_reason(urllib.error.HTTPError("u", 403, "forbidden", {}, None)),
                         "github-http-403")
        self.assertEqual(portal.failure_reason(RuntimeError("secret text")), "github-runtimeerror")
        self.assertEqual(portal.failure_reason(ValueError("unexpected secret text")), "github-valueerror")
        self.assertEqual(portal.failure_reason(ValueError("github-response-too-large")), "github-response-too-large")

    def test_modes_are_explicit(self):
        now = dt.datetime(2026, 12, 9, tzinfo=dt.timezone.utc)
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(portal.github_auth(now), (None, "public"))
        with patch.dict(os.environ, {"GITHUB_APP_SECRET_ARN": "arn:aws:secretsmanager:us-east-1:765761474007:secret:other-abc123"}, clear=True):
            self.assertEqual(portal.github_auth(now), (None, "failed"))

    def test_app_mode_reads_secret_and_caches_token(self):
        now = dt.datetime(2026, 12, 9, tzinfo=dt.timezone.utc)
        env = {"GITHUB_APP_SECRET_ARN": github_app.SECRET_ARN, "GITHUB_APP_ID": "6122381",
               "GITHUB_INSTALLATION_ID": "190603086"}
        client = Mock()
        client.get_secret_value.return_value = {"SecretString": TEST_PEM}
        with patch.dict(os.environ, env, clear=True), patch("boto3.client", return_value=client), \
             patch.object(portal, "github_fetch", return_value=token_payload()) as fetch, \
             patch.dict(portal.GITHUB_TOKEN_CACHE, {}, clear=True):
            token, mode = portal.github_auth(now)
            self.assertEqual(mode, "app")
            self.assertTrue(token.startswith("ghs_"))
            fetch.assert_called_once()
            again, mode = portal.github_auth(now)
            self.assertEqual((again, mode), (token, "app"))
            fetch.assert_called_once()  # cached in memory

    def test_failed_auth_never_falls_back_to_public_data(self):
        now = dt.datetime(2026, 12, 9, tzinfo=dt.timezone.utc)
        env = {"GITHUB_APP_SECRET_ARN": github_app.SECRET_ARN, "GITHUB_APP_ID": "6122381",
               "GITHUB_INSTALLATION_ID": "190603086"}
        client = Mock()
        client.get_secret_value.side_effect = RuntimeError("denied")
        with patch.dict(os.environ, env, clear=True), patch("boto3.client", return_value=client), \
             patch.dict(portal.GITHUB_TOKEN_CACHE, {"token": "x"}, clear=True):
            self.assertEqual(portal.github_auth(now), (None, "failed"))
            self.assertEqual(portal.GITHUB_TOKEN_CACHE, {})
            result = portal.release_center_evidence(now=now, cache=False)
            self.assertEqual(result, {"state": "unavailable", "reason": "github-auth-failed",
                                      "auth": "failed", "auth_error": "secret-read-failed"})

    def test_auth_failure_reason_is_fixed_and_non_secret(self):
        import urllib.error
        now = dt.datetime(2026, 12, 9, tzinfo=dt.timezone.utc)
        env = {"GITHUB_APP_SECRET_ARN": github_app.SECRET_ARN, "GITHUB_APP_ID": "6122381",
               "GITHUB_INSTALLATION_ID": "190603086"}
        client = Mock()
        client.get_secret_value.return_value = {"SecretString": TEST_PEM}
        cases = ((ValueError("installation-permissions-not-read-only"), "installation-permissions-not-read-only"),
                 (ValueError("some internal text"), "token-validation-failed"),
                 (urllib.error.HTTPError("https://api.github.com", 401, "no", {}, None), "token-request-http-401"),
                 (RuntimeError("socket details"), "token-request-failed"))
        for error, expected in cases:
            with patch.dict(os.environ, env, clear=True), patch("boto3.client", return_value=client), \
                 patch.object(portal.github_app, "installation_token", side_effect=error), \
                 patch.dict(portal.GITHUB_TOKEN_CACHE, {}, clear=True):
                self.assertEqual(portal.github_auth(now), (None, "failed"))
                self.assertEqual(portal.GITHUB_AUTH_REASON, expected)

    def test_app_permissions_are_sanitized(self):
        now = dt.datetime(2026, 12, 9, tzinfo=dt.timezone.utc)
        def fetch(path, *args, **kwargs):
            if path.startswith("commits?"):
                return []
            if path.startswith("actions/workflows/ci.yml"):
                return {"workflow_runs": []}
            if path.startswith("deployments?"):
                return []
            raise AssertionError(path)
        with patch.object(portal, "github_auth", return_value=("temporary", "app")), \
             patch.object(portal, "github_fetch", fetch), \
             patch.object(portal, "GITHUB_APP_PERMISSIONS", ["actions", "contents"]):
            result = portal.release_center_evidence(now=now, page=1, cache=False)
        self.assertEqual(result["auth"], "app")
        self.assertEqual(result["app_permissions"], ["actions", "contents"])

    def test_fetch_sets_bearer_only_in_backend(self):
        response = Mock()
        response.__enter__ = Mock(return_value=Mock(read=Mock(return_value=b"{}")))
        response.__exit__ = Mock(return_value=False)
        with patch("urllib.request.urlopen", return_value=response) as opener:
            portal.github_fetch("commits?sha=main", authorization="secret-token")
            request = opener.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "Bearer secret-token")
            self.assertTrue(request.full_url.startswith("https://api.github.com/repos/donardi-1997/bakata/"))
            opener.reset_mock()
            portal.github_fetch("app/installations/1/access_tokens", "POST", {}, "jwt-token")
            self.assertEqual(opener.call_args.args[0].full_url,
                             "https://api.github.com/app/installations/1/access_tokens")


if __name__ == "__main__":
    unittest.main()

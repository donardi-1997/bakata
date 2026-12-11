"""GitHub App authentication for the Control backend.

Zero third-party runtime dependencies: PEM/DER parsing and RS256
(PKCS#1 v1.5, SHA-256) use only the standard library. The private key is
read from Secrets Manager by the caller and is never logged, returned or
included in evidence. Installation tokens are cached in memory only.
"""
import base64
import binascii
import datetime as dt
import hashlib
import json
import re

REPOSITORY = "donardi-1997/bakata"
APP_ID = 6122381
INSTALLATION_ID = 190603086
SECRET_ARN = "arn:aws:secretsmanager:us-east-1:765761474007:secret:bakata/github-control/app-private-key-rdG5hE"
READ_PERMISSIONS = frozenset({"actions", "contents", "deployments", "metadata"})
RENEW_BEFORE_SECONDS = 300
JWT_LIFETIME_SECONDS = 540
JWT_CLOCK_SKEW_SECONDS = 60
TOKEN = re.compile(r"ghs_[A-Za-z0-9._-]{36,2048}")
DIGEST_INFO_SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")
RSA_OID = bytes.fromhex("06092a864886f70d010101")


def _tlv(data, offset):
    if not isinstance(data, bytes) or offset < 0 or offset + 2 > len(data):
        raise ValueError("invalid-key")
    tag, length = data[offset], data[offset + 1]
    start = offset + 2
    if length & 0x80:
        count = length & 0x7F
        if count == 0 or count > 4 or start + count > len(data):
            raise ValueError("invalid-key")
        length = int.from_bytes(data[start:start + count], "big")
        start += count
    end = start + length
    if end > len(data):
        raise ValueError("invalid-key")
    return tag, start, end


def _rsa_fields(der):
    tag, start, end = _tlv(der, 0)
    if tag != 0x30 or end != len(der):
        raise ValueError("invalid-key")
    offset, values = start, []
    for _ in range(4):  # version, modulus, public exponent, private exponent
        tag, inner_start, inner_end = _tlv(der, offset)
        if tag != 0x02 or inner_start == inner_end:
            raise ValueError("invalid-key")
        values.append(int.from_bytes(der[inner_start:inner_end], "big"))
        offset = inner_end
    version, modulus, exponent, private = values
    if version not in (0, 1) or exponent != 65537:
        raise ValueError("unsupported-key")
    if not 2048 <= modulus.bit_length() <= 4096 or modulus % 2 == 0 or not 0 < private < modulus:
        raise ValueError("unsupported-key")
    return modulus, private


def parse_private_key(pem):
    """PKCS#1 or PKCS#8 RSA private key -> (modulus, private exponent)."""
    if not isinstance(pem, str) or "BEGIN" not in pem or "END" not in pem:
        raise ValueError("invalid-key")
    lines = [line.strip() for line in pem.strip().splitlines() if line.strip()]
    if (len(lines) < 3 or not lines[0].startswith("-----BEGIN ")
            or not lines[0].endswith("-----") or not lines[-1].startswith("-----END ")):
        raise ValueError("invalid-key")
    label = lines[0][len("-----BEGIN "):-5]
    if label not in ("PRIVATE KEY", "RSA PRIVATE KEY") or lines[-1] != f"-----END {label}-----":
        raise ValueError("invalid-key")
    body = "".join(lines[1:-1])
    try:
        der = base64.b64decode(body, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("invalid-key")
    tag, start, end = _tlv(der, 0)
    if tag != 0x30 or end != len(der):
        raise ValueError("invalid-key")
    if label == "RSA PRIVATE KEY":
        return _rsa_fields(der)
    # PKCS#8 PrivateKeyInfo: version, AlgorithmIdentifier, OCTET STRING.
    tag, version_start, version_end = _tlv(der, start)
    if tag != 0x02 or der[version_start:version_end] != b"\x00":
        raise ValueError("invalid-key")
    _, algorithm_start, algorithm_end = _tlv(der, version_end)
    if der[algorithm_start:algorithm_end] != RSA_OID + b"\x05\x00":
        raise ValueError("invalid-key")
    tag, octet_start, octet_end = _tlv(der, algorithm_end)
    if tag != 0x04 or octet_end != len(der):
        raise ValueError("invalid-key")
    return _rsa_fields(der[octet_start:octet_end])


def sign_rs256(key, message):
    """Deterministic RSASSA-PKCS1-v1_5 SHA-256 signature."""
    if type(key) is not tuple or len(key) != 2 or not isinstance(message, bytes):
        raise ValueError("invalid-signing-input")
    modulus, private = key
    size = (modulus.bit_length() + 7) // 8
    encoded = DIGEST_INFO_SHA256 + hashlib.sha256(message).digest()
    if size < len(encoded) + 11:
        raise ValueError("unsupported-key")
    block = b"\x00\x01" + b"\xff" * (size - len(encoded) - 3) + b"\x00" + encoded
    return pow(int.from_bytes(block, "big"), private, modulus).to_bytes(size, "big")


def b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def jwt(app_id, key, now):
    """Short-lived App JWT: issued 60 s ago, expires in 9 minutes."""
    if not (isinstance(app_id, str) and app_id.isdigit() and 0 < int(app_id) < 10 ** 12):
        raise ValueError("invalid-app-id")
    if type(now) is not int or now <= 0:
        raise ValueError("invalid-time")
    header = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":"), sort_keys=True).encode())
    payload = b64url(json.dumps({"iat": now - JWT_CLOCK_SKEW_SECONDS,
                                "exp": now + JWT_LIFETIME_SECONDS, "iss": app_id},
                               separators=(",", ":"), sort_keys=True).encode())
    signing_input = (header + "." + payload).encode("ascii")
    return signing_input.decode("ascii") + "." + b64url(sign_rs256(key, signing_input))


def _expiry(value):
    try:
        stamp = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("invalid-token-expiry")
    if stamp.tzinfo is None:
        raise ValueError("invalid-token-expiry")
    return int(stamp.timestamp())


def installation_token(fetch, *, app_id, installation_id, pem, now, cache=None):
    """Mint or reuse a read-only installation token for the Bakata repository.

    ``fetch(path, method, body, authorization)`` is the only transport.
    The returned token must never be logged or rendered.
    """
    if type(installation_id) is not int or installation_id <= 0:
        raise ValueError("invalid-installation")
    if type(now) is not int or now <= 0:
        raise ValueError("invalid-time")
    if (type(cache) is dict and isinstance(cache.get("token"), str)
            and TOKEN.fullmatch(cache["token"]) and type(cache.get("expires")) is int
            and cache["expires"] - RENEW_BEFORE_SECONDS > now):
        return {"token": cache["token"], "expires": cache["expires"], "source": "cache"}
    key = parse_private_key(pem)
    payload = fetch(f"app/installations/{installation_id}/access_tokens", "POST", {},
                    jwt(str(app_id), key, now))
    if type(payload) is not dict:
        raise ValueError("invalid-installation-token")
    token = payload.get("token")
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise ValueError("invalid-installation-token")
    expires = _expiry(payload.get("expires_at"))
    if expires <= now + 60:
        raise ValueError("expired-installation-token")
    permissions = payload.get("permissions")
    if permissions is not None:
        if (type(permissions) is not dict or not set(permissions) <= READ_PERMISSIONS
                or any(value != "read" for value in permissions.values())):
            raise ValueError("installation-permissions-not-read-only")
    selection = payload.get("repository_selection")
    if selection not in (None, "selected", "all"):
        raise ValueError("invalid-repository-selection")
    repositories = payload.get("repositories")
    if repositories is not None:
        if (type(repositories) is not list
                or not any(type(row) is dict and row.get("full_name") == REPOSITORY for row in repositories)):
            raise ValueError("installation-repository-mismatch")
    if type(cache) is dict:
        cache.clear()
        cache.update(token=token, expires=expires,
                     permissions=sorted(permissions) if type(permissions) is dict else [])
    return {"token": token, "expires": expires, "source": "minted",
            "permissions": sorted(permissions) if type(permissions) is dict else []}

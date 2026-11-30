"""Explicit HTTPS publisher for the minimized IC-07 WordPress snapshot."""
from datetime import datetime, timezone
import hashlib
import hmac
import http.client
import json
import os
import sys
from urllib.parse import urlsplit

from .commercial_center import MAX_OUTPUT, encode, unique_object

_SCHEMA = "bakata-commercial-center-v1"
_MAX_RESPONSE = 4096
_TIMEOUT_SECONDS = 5


def signed_headers(body: bytes, secret: str, timestamp: int | None = None) -> dict[str, str]:
    """Build the exact wire signature expected by CommercialCenterIngest."""
    if not isinstance(body, bytes) or not 0 < len(body) <= MAX_OUTPUT:
        raise ValueError("Invalid commercial center body size")
    if not isinstance(secret, str) or len(secret.encode("utf-8")) < 32:
        raise ValueError("HMAC key must contain at least 32 bytes")
    if timestamp is None:
        timestamp = int(datetime.now(timezone.utc).timestamp())
    if type(timestamp) is not int or not 1_000_000_000 <= timestamp <= 9_999_999_999:
        raise ValueError("Invalid signing timestamp")

    try:
        canonical_body = body[:-1] if body.endswith(b"\n") else body
        data = json.loads(canonical_body.decode("ascii"), object_pairs_hook=unique_object)
        canonical = encode(data).encode("ascii")
    except (UnicodeDecodeError, ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("Invalid commercial center export") from exc
    if not isinstance(data, dict) or canonical != canonical_body or data.get("schema") != _SCHEMA:
        raise ValueError("Expected canonical commercial center export")
    if any(data.get(flag) is not False for flag in (
        "evidence_authenticated", "spend_authorized", "execution_authorized", "woo_mutation"
    )):
        raise ValueError("Commercial center export must remain review-only")

    stamp = str(timestamp)
    message = f"bakata-commercial-center-v1\n{stamp}\n{hashlib.sha256(body).hexdigest()}".encode("ascii")
    signature = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-Bakata-Timestamp": stamp,
        "X-Bakata-Signature": f"v1={signature}",
    }


def publish(body: bytes, endpoint: str, secret: str, *, timestamp: int | None = None) -> None:
    """POST an export to one configured HTTPS endpoint; redirects are never followed."""
    headers = signed_headers(body, secret, timestamp)
    if not isinstance(endpoint, str) or len(endpoint) > 2048:
        raise ValueError("Invalid commercial center endpoint")
    target = urlsplit(endpoint)
    if (target.scheme != "https" or not target.hostname or target.username is not None
        or target.password is not None or target.fragment or target.query):
        raise ValueError("Commercial center endpoint must be a plain HTTPS URL")
    try:
        port = target.port or 443
    except ValueError as exc:
        raise ValueError("Invalid commercial center endpoint port") from exc
    if not 1 <= port <= 65535:
        raise ValueError("Invalid commercial center endpoint port")

    path = target.path or "/"
    connection = http.client.HTTPSConnection(target.hostname, port, timeout=_TIMEOUT_SECONDS)
    try:
        connection.request("POST", path, body=body, headers=headers)
        response = connection.getresponse()
        # Do not include or log response bodies: deployment errors may contain sensitive detail.
        response.read(_MAX_RESPONSE + 1)
        if response.status != 200:
            raise RuntimeError(f"Commercial center publisher rejected (HTTP {response.status})")
    finally:
        connection.close()


def main() -> None:
    """Publish one upstream export from stdin; never fetch or create source data."""
    endpoint = os.environ.get("BAKATA_COMMERCIAL_CENTER_URL", "")
    secret = os.environ.get("BAKATA_COMMERCIAL_CENTER_HMAC_KEY", "")
    body = sys.stdin.buffer.read(MAX_OUTPUT + 1)
    try:
        publish(body, endpoint, secret)
    except (ValueError, RuntimeError, OSError, http.client.HTTPException):
        sys.exit("Commercial center delivery failed; review endpoint and service logs.")
    print("Commercial center snapshot accepted.")


if __name__ == "__main__":
    main()

"""Offline service-to-service authorization for a specific marketing review.

A trusted issuer must authenticate the human separately before signing.
No identity provider, token issuer, endpoint, or deployment is enabled here.
"""
import hashlib
import hmac
import re
import time

from .experiment_ledger import canonical
from .marketing_review_store import ReviewStore, MAX_REVIEWS
from .references import ref

FIELDS = frozenset(("version", "audience", "issuer_ref", "reviewer_ref",
                    "archive_ref", "experiment_ref", "review_revision",
                    "preview_sha256", "decision", "issued_at", "expires_at"))
DOMAIN = b"bakata-marketing-review-grant-v1\x00"
MAX_TTL = 120


def _hex(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


class ReviewAuthorization:
    """Trusted local configuration, deny by default.

    The key authenticates the issuer, not the human. Each grant scope is an
    explicit (reviewer, archive, experiment) tuple. Never populate from a request.
    """
    def __init__(self, *, audience, issuer_ref, key, allowed_scopes):
        self.audience = ref(audience)
        self.issuer_ref = ref(issuer_ref)
        if type(key) is not bytes or len(key) != 32:
            raise ValueError("A dedicated 32-byte issuer key is required")
        if type(allowed_scopes) not in (tuple, list) or len(allowed_scopes) > 256:
            raise ValueError("Invalid reviewer scope configuration")
        scopes = set()
        for scope in allowed_scopes:
            if type(scope) is not tuple or len(scope) != 3:
                raise ValueError("Invalid reviewer scope")
            scopes.add(tuple(ref(part) for part in scope))
        self._key = key
        self._scopes = frozenset(scopes)

    def require_scope(self, reviewer_ref, scope):
        """Check trusted session principal eligibility before showing evidence."""
        reviewer = ref(reviewer_ref)
        if type(scope) is not tuple or len(scope) != 2:
            raise ValueError("Invalid review scope")
        archive, experiment = (ref(value) for value in scope)
        if (reviewer, archive, experiment) not in self._scopes:
            raise ValueError("Review grant scope denied")

    def _verify(self, grant, signature, scope):
        if type(grant) is not dict or set(grant) != FIELDS or not _hex(signature):
            raise ValueError("Invalid review grant")
        # Copy scalar claims once. No caller-supplied time or unsigned identity.
        claims = dict(grant)
        for field in ("audience", "issuer_ref", "reviewer_ref", "archive_ref", "experiment_ref"):
            ref(claims[field])
        if (claims["version"] != "marketing-review-grant-v1"
                or claims["decision"] != "accept"
                or not _hex(claims["preview_sha256"])
                or type(claims["review_revision"]) is not int
                or not 0 <= claims["review_revision"] <= MAX_REVIEWS
                or any(type(claims[k]) is not int or not 0 <= claims[k] <= 253402300799
                       for k in ("issued_at", "expires_at"))):
            raise ValueError("Invalid review grant")
        expected = hmac.new(self._key, DOMAIN + canonical(claims).encode("ascii"),
                            hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise ValueError("Invalid review grant signature")
        now = time.time()
        issued, expires = claims["issued_at"], claims["expires_at"]
        if not (issued <= now < expires and 0 < expires - issued <= MAX_TTL):
            raise ValueError("Review grant expired or outside validity window")
        if (claims["audience"] != self.audience
                or claims["issuer_ref"] != self.issuer_ref
                or (claims["archive_ref"], claims["experiment_ref"]) != scope
                or (claims["reviewer_ref"], *scope) not in self._scopes):
            raise ValueError("Review grant scope denied")
        return claims

    def accept(self, store, ledger, *, grant, signature, metrics_batch, attribution, policy):
        """Verify issuer and permission, then use the existing preview/CAS gate."""
        if not isinstance(store, ReviewStore):
            raise ValueError("Verified review store required")
        claims = self._verify(grant, signature, store.scope)
        return store.accept_preview(ledger, claims["review_revision"],
            metrics_batch=metrics_batch, attribution=attribution, policy=policy,
            reviewer_ref=claims["reviewer_ref"], preview_sha256=claims["preview_sha256"])

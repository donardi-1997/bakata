"""Private, offline review screen and session-scoped candidate workflow.

Only a trusted adapter may construct a session after authenticating a human.
No HTTP server, upload, identity provider or production route is included.
"""
import html
import json
import secrets
import time

from .experiment_ledger import canonical
from .marketing_center import MAX_CONFIG_BYTES
from .marketing_review_authorization import ReviewAuthorization
from .marketing_review_store import ReviewStore
from .references import ref

CANDIDATE_TTL = 300


def _render(value):
    """Escape all strings, including dictionary keys; no active HTML."""
    if type(value) is dict:
        return "<dl>" + "".join("<dt>" + html.escape(k) + "</dt><dd>" +
                                _render(v) + "</dd>" for k,v in value.items()) + "</dl>"
    if type(value) is list:
        return "<ul>" + "".join("<li>" + _render(v) + "</li>" for v in value) + "</ul>"
    if value is None:
        return "Sin datos"
    if type(value) is bool:
        return "Sí" if value else "No"
    return html.escape(str(value))


class ReviewSession:
    """One pending candidate per authenticated adapter session.

    Use on the owning service thread, with its own ledger/store connections.
    Caller must enforce session expiry, logout, CSRF and explicit human decision.
    Candidate objects and grants never need to be sent to the browser.
    """
    def __init__(self, store, ledger, authorization, *, reviewer_ref):
        if not isinstance(store, ReviewStore) or not isinstance(authorization, ReviewAuthorization):
            raise ValueError("Trusted review components required")
        self._reviewer = ref(reviewer_ref)
        authorization.require_scope(self._reviewer, store.scope)
        self._store, self._ledger, self._auth = store, ledger, authorization
        self._candidate = None
        self._closed = False

    def _check(self):
        if self._closed:
            raise ValueError("Review session closed")
        self._auth.require_scope(self._reviewer, self._store.scope)

    def stage(self, *, metrics_batch, attribution, policy):
        """Accept objects from a trusted producer, not a browser or upload."""
        self._check()
        raw = canonical(dict(metrics_batch=metrics_batch, attribution=attribution, policy=policy))
        if len(raw.encode("ascii")) > MAX_CONFIG_BYTES:
            raise ValueError("Review input exceeds capacity")
        preview = self._store.preview(self._ledger, **json.loads(raw))
        token = secrets.token_hex(32)
        self._candidate = (token, time.monotonic() + CANDIDATE_TTL, raw, preview)
        return self.view(token)

    def _pending(self, token):
        self._check()
        if self._candidate is not None and time.monotonic() >= self._candidate[1]:
            self._candidate = None
        if (type(token) is not str or self._candidate is None
                or token != self._candidate[0]):
            raise ValueError("Review candidate missing or expired")
        return self._candidate

    def view(self, token):
        _, _, _, preview = self._pending(token)
        # Detach the displayed data; callers cannot modify the retained preview.
        return {"candidate_ref": token, **json.loads(canonical(preview))}

    def render(self, token):
        """Inert HTML fragment for an authenticated internal screen."""
        view = self.view(token)
        return ('<section lang="es"><h1>Revisión de marketing Bakatá</h1>'
                '<p>Evaluación offline. No autoriza gasto ni campañas. '
                'Revisa los importes en centavos COP y sus referencias de integridad.</p>'
                '<h2>Evidencia y evaluación</h2>' + _render(view["projection"]) +
                '<h2>Identidad de la revisión</h2>' +
                _render({k:view[k] for k in ("review_revision","review_head_sha256",
                    "config_sha256","preview_sha256","review_authorized")}) +
                '</section>')

    def approve(self, token, *, grant, signature):
        """Explicit adapter action; signed claims must match this exact session."""
        _, _, raw, preview = self._pending(token)
        if type(grant) is not dict:
            raise ValueError("Review grant required")
        claims = dict(grant)
        if (claims.get("reviewer_ref") != self._reviewer
                or claims.get("preview_sha256") != preview["preview_sha256"]
                or claims.get("review_revision") != preview["review_revision"]):
            raise ValueError("Grant does not match review session")
        result = self._auth.accept(self._store, self._ledger, grant=claims,
                                   signature=signature, **json.loads(raw))
        self._candidate = None
        return result

    def discard(self, token):
        self._pending(token)
        self._candidate = None
        return {"status":"discarded"}

    def close(self):
        """Logout/session invalidation hook; does not own database connections."""
        self._candidate = None
        self._closed = True

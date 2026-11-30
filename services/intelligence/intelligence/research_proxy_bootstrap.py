"""Materialize one pinned proxy mTLS package without exposing secret bytes.

This is a dependency-injected boundary: the caller supplies the reviewed
Secrets Manager reader. It deliberately contains no SDK setup, credentials,
retry loop, logging, provider request or worker delivery path.
"""
from .research_fixture_secret_versions import binding,load_version
from .research_mtls_package import materialize


def bootstrap(reader,expected,root,*,clock):
    """Consume the proxy's exact current secret once and materialize its bundle.

    The reader must request the binding's exact version together with
    ``AWSCURRENT``. Errors are intentionally redacted and do not permit a
    fallback read. The returned value is materializer metadata only.
    """
    try:
        now=int(clock())
        expected=binding(expected,now=now)
        if expected["descriptor"]["role"]!="proxy":
            raise ValueError()
        raw=load_version(reader,expected,now=now)
        return materialize(raw,expected["descriptor"],root,clock=clock)
    except Exception:
        raise ValueError("Pinned proxy bootstrap unavailable; stop without retry") from None

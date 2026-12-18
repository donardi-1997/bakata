"""Use the SDK's models and TLS bundle for provisioned AWS clients."""
import math
from pathlib import Path
import sys
import threading

from host_agent_credentials import CredentialsError


class DeadlineExpired(CredentialsError):
    """A transport/SDK operation did not finish inside its deadline.

    ``invoked`` records whether the underlying operation was started: a
    pre-dispatch expiry is a definitive no-call, while an expiry after the
    operation started is ambiguous (the remote side may have acted).
    """

    def __init__(self, code="request-deadline-exceeded", *, invoked=False):
        super().__init__(code)
        self.invoked = bool(invoked)


def pinned_config(deadline_remaining=None):
    from botocore.config import Config
    from host_agent_credentials import (
        SDK_CONNECT_TIMEOUT_SECONDS, SDK_READ_TIMEOUT_SECONDS)

    connect_timeout = SDK_CONNECT_TIMEOUT_SECONDS
    read_timeout = SDK_READ_TIMEOUT_SECONDS
    if deadline_remaining is not None:
        # BROKER-D11 (pendiente Sol MAX): the per-request deadline caps the
        # SDK connect/read timeouts too; a small remaining budget is never
        # replaced by the fixed 5/10 s defaults.
        remaining = float(deadline_remaining)
        if not math.isfinite(remaining) or remaining <= 0:
            raise DeadlineExpired("request-deadline-exceeded", invoked=False)
        connect_timeout = min(connect_timeout, remaining)
        read_timeout = min(read_timeout, remaining)

    return Config(
        connect_timeout=connect_timeout,
        read_timeout=read_timeout,
        retries={"total_max_attempts": 1},
        use_fips_endpoint=False, use_dualstack_endpoint=False,
        ignore_configured_endpoint_urls=True,
        proxies={}, proxies_config={"proxy_ca_bundle": False})


def _close_late_result(result):
    if type(result) is dict:
        body = result.get("Body")
        close = getattr(body, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass


def call_with_deadline(fn, *, deadline, monotonic, args=(), kwargs=None,
                       closer=None, late_result_check=True):
    """Run ``fn(*args, **kwargs)`` bounded by one absolute deadline.

    The deadline is checked before launch (no call at all when already
    expired), the operation is bounded by the remaining budget (the SDK
    transport itself gets the min() timeouts via ``pinned_config``), and a
    late result is discarded rather than returned. A late body is closed.
    ``DeadlineExpired.invoked`` distinguishes "never dispatched" from
    "possibly reached the remote side".
    """
    kwargs = {} if kwargs is None else dict(kwargs)
    if deadline is None:
        return fn(*args, **kwargs)
    left = deadline - monotonic()
    if not math.isfinite(left) or left <= 0:
        raise DeadlineExpired("request-deadline-exceeded", invoked=False)

    box = {}
    done = threading.Event()
    timed_out = threading.Event()

    def target():
        try:
            result = fn(*args, **kwargs)
            if timed_out.is_set():
                _close_late_result(result)
            else:
                box["value"] = result
        except BaseException as exc:  # propagate original exception type
            if not timed_out.is_set():
                box["exc"] = exc
        finally:
            done.set()

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    if not done.wait(max(0.0, left)):
        timed_out.set()
        if closer is not None:
            try:
                closer()
            except Exception:
                pass
        raise DeadlineExpired("request-deadline-exceeded", invoked=True)
    # A fake/advanced clock may have crossed the deadline while the call
    # completed: the result is late and must not be accepted. Callers that
    # need to classify the late response (e.g. window expiry) can disable
    # this check and enforce the deadline themselves before acting.
    if late_result_check and monotonic() >= deadline:
        if closer is not None:
            try:
                closer()
            except Exception:
                pass
        _close_late_result(box.get("value"))
        raise DeadlineExpired("request-deadline-exceeded", invoked=True)
    if "exc" in box:
        raise box["exc"]
    return box.get("value")


def _real_botocore_modules():
    # Offline doubles may replace only the parent module. Never reuse a
    # real submodule cached before a fake parent was installed.
    try:
        import botocore
    except ImportError:
        return None
    parent = sys.modules.get("botocore")
    if parent is not botocore or not hasattr(parent, "__path__"):
        return None
    try:
        import botocore.loaders
        import botocore.session
    except ImportError:
        raise CredentialsError("sdk-loader-unavailable") from None
    if getattr(parent, "session", None) is not botocore.session \
            or getattr(parent, "loaders", None) is not botocore.loaders:
        raise CredentialsError("sdk-loader-unavailable")
    return botocore, botocore.loaders, botocore.session


def sdk_ca_bundle():
    """Pin verification to the provisioned SDK bundle, independent of env."""
    modules = _real_botocore_modules()
    if modules is None:
        return None  # offline SDK doubles
    botocore = modules[0]
    package_file = getattr(botocore, "__file__", None)
    if not package_file:
        raise CredentialsError("sdk-ca-bundle-unavailable")
    bundle = Path(package_file).parent / "cacert.pem"
    if not bundle.is_file():
        raise CredentialsError("sdk-ca-bundle-unavailable")
    return str(bundle)


def verify_kwarg():
    bundle = sdk_ca_bundle()
    return {"verify": bundle} if bundle is not None else {}


def _limited_botocore_session():
    """Exclude user models (~/.aws/models) as well as AWS_DATA_PATH."""
    modules = _real_botocore_modules()
    if modules is None:
        return None
    _botocore, loaders_module, session_module = modules
    loader_cls = getattr(loaders_module, "Loader", None)
    session_cls = getattr(session_module, "Session", None)
    if not callable(loader_cls) or not callable(session_cls):
        raise CredentialsError("sdk-loader-unavailable")
    builtin = getattr(loader_cls, "BUILTIN_DATA_PATH", None)
    if not builtin:
        raise CredentialsError("sdk-loader-unavailable")
    loader = loader_cls(extra_search_paths=[builtin], include_default_search_paths=False)
    session = session_cls()
    register = getattr(session, "register_component", None)
    if not callable(register):
        register = getattr(getattr(session, "_components", None), "register_component", None)
    if not callable(register):
        raise CredentialsError("sdk-loader-unavailable")
    register("data_loader", loader)
    return session


def provisioned_session(boto3_module, **kwargs):
    session = _limited_botocore_session()
    if session is not None:
        kwargs["botocore_session"] = session
    return boto3_module.Session(**kwargs)

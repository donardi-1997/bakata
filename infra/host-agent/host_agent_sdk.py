"""Use the SDK's models and TLS bundle for provisioned AWS clients."""
from pathlib import Path
import sys

from host_agent_credentials import CredentialsError


def pinned_config():
    from botocore.config import Config

    return Config(
        connect_timeout=5, read_timeout=10,
        retries={"total_max_attempts": 1},
        use_fips_endpoint=False, use_dualstack_endpoint=False,
        ignore_configured_endpoint_urls=True,
        proxies={}, proxies_config={"proxy_ca_bundle": False})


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

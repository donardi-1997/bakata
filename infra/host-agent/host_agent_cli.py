#!/usr/bin/env python3
"""Host Agent entry point: unprivileged poll, fixed observe, create-only receipt.

No role assumption, no ListBucket and no SSM client live on this path. The
credentials come from the host identity configured by the operator; the
poller and the executor can be run as separate units with separate sessions.

``poll-signal`` is the poller half of the split: it reads only the slot with
the poller session and writes a local signal. It never builds an executor
Agent, so no claim, receipt, approval/artifact read or execution can happen
in the poller process. The systemd ``.path`` unit watching that signal
starts the executor unit; its ``poll`` gate then checks the durable
consumed-signal mark before any S3 client or session is built (already
consumed = closed ``skipped`` no-op, never a re-execution), and records
the mark only after a definitive poll outcome. The signal payload itself
is never authority: a consuming poll still re-reads and re-validates the
slot and the pinned approval from S3 under the executor session. On the
executor path (``poll``/``run``) the base client serves only the exact
slot reads; after an operation is read from the slot, the runtime asks
the configured session-policy client factory for a client narrowed to
that operation (``host_agent_session_policy``) and uses it for every
approval/claim/receipt/artifact access. The default factory lazily
builds that session through an STS provider; if the provider in the real
environment cannot impose the policy (the live Roles Anywhere/STS
trust/broker is still an accreditation gate), the factory fails and the
runtime blocks the delivery without claiming or executing -- it never
falls back to the wider base client for executor access. The service
credentials config path is passed **by CLI argument**
(``--credentials-config``): the accredited units always pass it
(``poll-signal``, executor ``poll``, combined ``run`` and the root
stage ``run --stage-only``), so an empty or hostile
``EnvironmentFile`` entry cannot annul the route an ``Environment=``
line fixes -- when the argument is present it wins over the
``BAKATA_HOST_AGENT_CREDENTIALS_CONFIG`` environment variable, and
when it is required and absent the CLI fails closed before building
any client. Only an explicit manual ``poll`` without the argument
may use the legacy operator session (no provisioned config); the
validated terna from the helper-maintained 0600 file is passed
*explicitly* to every boto3 ``Session`` (base S3 and STS) whenever a
provisioned config is in force -- never the default chain.
``AWS_DEFAULT_PROFILE``/``AWS_PROFILE``, the environment/container/
web-identity credential sources and every endpoint/CA-bundle
override (``AWS_ENDPOINT_URL*``/``AWS_CA_BUNDLE``) are neutralized,
and *both* SDK files (``AWS_SHARED_CREDENTIALS_FILE`` and
``AWS_CONFIG_FILE``) are pinned to the empty device file so botocore
can never re-read the helper path behind the validated snapshot;
IMDS stays disabled. A missing or custody-invalid managed pair is an error with
no fallback. In ``run``/``poll-signal`` (and provisioned ``poll``)
the base slot client is renewed before each cycle when the
provisioned credentials rotate: the generation is updated only after
a successful rebuild, and a failed rebuild aborts that cycle
unavailable instead of silently reading with the previous client.
Poller and executor keep private state/config/credential
directories per UID; only ``signal.json`` (executor-readable) and
``consumed-signal.json`` (poller-readable) are shared, in their own
provisioned directories (``--signal-dir``/``--consumed-signal-dir``).
"""
import argparse
import datetime as dt
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import sys
import time

import host_agent_claim as claim
import host_agent_credentials as credentials_helper
import host_agent_envelope as envelope
import host_agent_identity as identity
import host_agent_observe as observe
import host_agent_poll_signal as poll_signal
import host_agent_receipt as receipt
import host_agent_runtime as runtime
import host_agent_session_policy as session_policy
import host_agent_slot as slot
import host_agent_stage as stage
import host_agent_state as state

CREDENTIALS_CONFIG_ENV = "BAKATA_HOST_AGENT_CREDENTIALS_CONFIG"

# Environment credential sources that must never win over the
# helper-maintained shared credentials file (M-1): boto3's default chain
# consults explicit environment credentials, container credential
# endpoints and web-identity token files before the shared file, and a
# selected profile can redirect it elsewhere, so all of them are removed
# centrally here -- the only place that points the session at the helper
# file -- before any boto3 session is built. IMDS is disabled outright:
# with no file, profile or endpoint left, the helper file is the sole
# credential source and there is no fallback.
_ENV_CREDENTIALS_TO_REMOVE = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
    "AWS_CONTAINER_CREDENTIALS_FULL_URI",
    "AWS_WEB_IDENTITY_TOKEN_FILE",
    "AWS_PROFILE",
    "AWS_DEFAULT_PROFILE",
    # Endpoint/CA/model overrides: botocore would otherwise happily
    # talk to an environment-chosen S3/STS endpoint (including a
    # FIPS variant), through an environment proxy, with an
    # environment CA bundle, or against environment-supplied
    # service models even for an explicit-terna session. Provisioned
    # mode removes every one of them (see also the dynamic
    # ``AWS_ENDPOINT_URL*`` sweep in ``_neutralize_aws_env``); the
    # clients below additionally pin the transport in their
    # ``botocore.config.Config`` (``_pinned_sdk_config``).
    "AWS_ENDPOINT_URL",
    "AWS_ENDPOINT_URL_S3",
    "AWS_ENDPOINT_URL_STS",
    "AWS_CA_BUNDLE",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "AWS_USE_FIPS_ENDPOINT",
    "AWS_USE_DUALSTACK_ENDPOINT",
    "AWS_IGNORE_CONFIGURED_ENDPOINT_URLS",
    "AWS_ENDPOINT_DISCOVERY_ENABLED",
    "AWS_ACCOUNT_ID_ENDPOINT_MODE",
    "AWS_STS_REGIONAL_ENDPOINTS",
    "AWS_S3_US_EAST_1_REGIONAL_ENDPOINT",
    "AWS_EC2_METADATA_SERVICE_ENDPOINT",
    "AWS_EC2_METADATA_SERVICE_ENDPOINT_MODE",
    "AWS_DATA_PATH",
    "BOTO_DATA_PATH",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "SSL_CERT_FILE",
    "BOTO_EXPERIMENTAL__ADD_PROXY_HOST_HEADER",
)

# Proxy variables (any case spelling): the pinned SDK config carries
# ``proxies={}`` and the environment copies are removed outright, so
# no ambient HTTP(S) proxy can ever be selected for S3/STS traffic.
_PROXY_ENV_NAMES = frozenset((
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"))


def _neutralize_aws_env(credentials_file=None):
    """Strip every ambient AWS credential/endpoint source.

    Profile selection (both spellings), explicit keys, container and
    web-identity endpoints, endpoint-URL and CA-bundle overrides
    all go. In provisioned mode *both* SDK files -- shared
    credentials and config -- are pinned to the empty device file:
    botocore re-opens ``AWS_SHARED_CREDENTIALS_FILE`` by path even
    when an explicit terna was passed to the Session, so pointing
    it at the helper file would let the SDK re-read (or substitute)
    credentials behind the validated snapshot's back. Only the
    already-validated terna reaches the SDK, explicitly (see
    ``_helper_session``). IMDS stays disabled. The legacy
    ``credentials_file`` argument is accepted for call-site
    compatibility and deliberately not used as an SDK path.
    """
    del credentials_file
    for name in _ENV_CREDENTIALS_TO_REMOVE:
        os.environ.pop(name, None)
    # Dynamic sweep: every ``AWS_ENDPOINT_URL`` variant (per-service
    # spellings included) and every proxy variable in any case.
    for name in list(os.environ):
        upper = name.upper()
        if upper.startswith("AWS_ENDPOINT_URL") \
                or upper in _PROXY_ENV_NAMES:
            os.environ.pop(name, None)
    os.environ["AWS_CONFIG_FILE"] = os.devnull
    os.environ["AWS_SHARED_CREDENTIALS_FILE"] = os.devnull
    os.environ["AWS_EC2_METADATA_DISABLED"] = "true"


def _pinned_sdk_config():
    """Botocore config with the transport pinned for S3/STS clients.

    FIPS and dualstack endpoints off, configured endpoint URLs
    ignored (``ignore_configured_endpoint_urls``), and no proxies at
    all -- so even an environment that regains a contaminating
    variable between neutralization and client construction cannot
    select an endpoint FIPS variant, an ambient endpoint URL or a
    proxy for the base, STS or narrowed client built from this.
    TLS verification is pinned separately at every client site
    (``verify=<SDK bundle>``, :func:`_verify_kwarg`): this botocore
    ``Config`` carries no ``verify`` option.
    """
    from botocore.config import Config
    return Config(
        connect_timeout=5, read_timeout=10,
        retries={"total_max_attempts": 1},
        use_fips_endpoint=False, use_dualstack_endpoint=False,
        ignore_configured_endpoint_urls=True,
        proxies={}, proxies_config={"proxy_ca_bundle": False})


def _real_botocore_modules():
    """``(botocore, loaders, session)`` for a REAL botocore, else None.

    Offline doubles patch ``sys.modules["botocore"]`` with a fake
    module (no ``__path__``); a real submodule cached by an
    earlier real import must never be reused under such a fake
    parent, so the imported parent must be the ``sys.modules``
    entry and a package.
    """
    try:
        import botocore
        import botocore.loaders
        import botocore.session
    except Exception:
        return None
    parent = sys.modules.get("botocore")
    if parent is not botocore or not hasattr(parent, "__path__"):
        return None
    if getattr(parent, "session", None) is not botocore.session \
            or getattr(parent, "loaders", None) is not botocore.loaders:
        return None
    return botocore, botocore.loaders, botocore.session


def _sdk_ca_bundle():
    """Path of the CA bundle shipped inside the provisioned SDK.

    Returns ``None`` only when no real botocore is importable at
    all (offline test doubles patch ``sys.modules`` with fakes
    lacking ``botocore.session``); with a real botocore present a
    missing bundle fails closed instead of degrading to an
    environment/certifi-resolved verification.
    """
    modules = _real_botocore_modules()
    if modules is None:
        return None
    botocore = modules[0]
    package_file = getattr(botocore, "__file__", None)
    if not package_file:
        raise credentials_helper.CredentialsError(
            "sdk-ca-bundle-unavailable")
    bundle = Path(package_file).parent / "cacert.pem"
    if not bundle.is_file():
        raise credentials_helper.CredentialsError(
            "sdk-ca-bundle-unavailable")
    return str(bundle)


def _verify_kwarg():
    """``{"verify": <SDK bundle>}`` for every pinned client site."""
    bundle = _sdk_ca_bundle()
    return {"verify": bundle} if bundle is not None else {}


def _limited_botocore_session():
    """A botocore session whose data loader sees ONLY SDK models.

    Removing ``AWS_DATA_PATH`` is not enough: the default loader
    also searches the per-user model directory (``~/.aws/models``)
    BEFORE the bundled models, so a user-seeded service model
    (e.g. a future-dated ``s3`` model with a hostile endpoint
    prefix) would win over the SDK's. The provisioned sessions
    therefore carry a loader limited to the model directory
    distributed with botocore itself (boto3 may additionally
    append its own packaged ``data`` directory -- still SDK
    distribution, never a user path). Returns ``None`` only for
    test doubles with no real ``botocore.session``; a real
    botocore whose loader cannot be limited fails closed.
    """
    modules = _real_botocore_modules()
    if modules is None:
        return None
    _botocore, loaders_module, session_module = modules
    loader_cls = getattr(loaders_module, "Loader", None)
    session_cls = getattr(session_module, "Session", None)
    if not callable(loader_cls) or not callable(session_cls):
        raise credentials_helper.CredentialsError(
            "sdk-loader-unavailable")
    builtin = getattr(loader_cls, "BUILTIN_DATA_PATH", None)
    if not builtin:
        raise credentials_helper.CredentialsError(
            "sdk-loader-unavailable")
    loader = loader_cls(extra_search_paths=[builtin],
                        include_default_search_paths=False)
    bsession = session_cls()
    register = getattr(bsession, "register_component", None)
    if not callable(register):
        components = getattr(bsession, "_components", None)
        register = getattr(components, "register_component", None)
    if not callable(register):
        raise credentials_helper.CredentialsError(
            "sdk-loader-unavailable")
    register("data_loader", loader)
    return bsession


def _provisioned_boto3_session(boto3_module, **kwargs):
    """``boto3.Session`` over the SDK-models-only botocore session."""
    bsession = _limited_botocore_session()
    if bsession is not None:
        kwargs["botocore_session"] = bsession
    return boto3_module.Session(**kwargs)


def _provisioned_credentials(expected_role=None, credentials_config=None,
                             *, required=False, config_service=None,
                             config_custody=None):
    """Ensure the helper for ``expected_role``; return its terna or None.

    ``credentials_config`` (the CLI argument the units always pass)
    takes precedence over the environment variable, so an empty
    ``EnvironmentFile`` value can never annul the provisioned route.
    With ``required`` (poll-signal/run/stage, or any explicit
    argument) a missing/empty config raises instead of returning
    ``None``: only an explicit manual ``poll`` without either may
    fall back to the legacy operator session. The expected role is
    enforced against the provisioned config (``poller`` for the
    signaler, ``executor`` for executor/stage) before the signer
    runs, and the returned terna is read back from the managed 0600
    pair with full custody/generation/TTL validation. Any failure
    raises ``CredentialsError``: there is no fallback session.
    """
    # Validate argument types before anything else: a non-string
    # role/config (e.g. ``[]``) must fail closed here, never raise a
    # TypeError a retry could turn into a default/alternate session.
    if expected_role is not None and not isinstance(expected_role, str):
        raise credentials_helper.CredentialsError(
            "invalid-provisioned-config")
    if credentials_config is not None and (
            not isinstance(credentials_config, str)
            or not credentials_config):
        raise credentials_helper.CredentialsError(
            "credentials-config-required")
    config_path = credentials_config
    if config_path is None:
        config_path = os.environ.get(CREDENTIALS_CONFIG_ENV)
    if not config_path:
        if required:
            raise credentials_helper.CredentialsError(
                "credentials-config-required")
        return None
    # Service route: the signer config's fstat must carry the exact
    # documented custody of THIS service (``poller``/``executor``/
    # ``stage``; derived from the expected role when the caller does
    # not name the stage service explicitly). The effective-uid
    # manual exception never applies here; an explicit
    # ``config_custody`` triple is the manual/test pin only.
    if config_service is not None and config_service not in (
            "poller", "executor", "stage"):
        raise credentials_helper.CredentialsError(
            "invalid-provisioned-config")
    service = config_service or {
        "poller": "poller", "executor": "executor"}.get(expected_role)
    _neutralize_aws_env()
    meta = credentials_helper.ensure_credentials(
        config_path, role=expected_role, service=service,
        config_custody=config_custody)
    _neutralize_aws_env(meta["credentials_file"])
    return meta


_LAST_CLIENT_GENERATION = None


def _reset_client_generation():
    global _LAST_CLIENT_GENERATION
    _LAST_CLIENT_GENERATION = None


def _generation_key(meta):
    """Identity of one validated credential snapshot.

    The generation digest (digest of the managed-file bytes) is the
    key whenever the snapshot carries one: a rotation with the same
    access key and expiry but a different secret has a different
    digest and must rebuild. Legacy snapshots without a digest fall
    back to a digest of the terna itself, then to
    ``(access_key_id, expires_at)`` for test doubles without either.
    """
    if meta is None:
        return None
    generation = meta.get("generation")
    if isinstance(generation, str) and generation:
        return ("generation", generation, meta.get("role"),
                meta.get("profile_arn"))
    secret, token = meta.get("secret_access_key"), meta.get("session_token")
    if isinstance(secret, str) and secret and isinstance(token, str) \
            and token:
        return (meta.get("access_key_id"), meta.get("expires_at"),
                hashlib.sha256(
                    secret.encode("utf-8") + b"\x00"
                    + token.encode("utf-8")).hexdigest())
    return (meta.get("access_key_id"), meta.get("expires_at"))


def _helper_session(meta, profile=None):
    """A boto3 Session from the helper terna, never the default chain."""
    import boto3
    if meta is not None:
        # Neutralize at the session-construction point itself: the
        # SDK reads endpoint/proxy/CA/model environment sources
        # while building the session, so a snapshot caller that
        # bypasses ``_provisioned_credentials`` still gets the
        # pinned transport environment.
        _neutralize_aws_env()
        # Build only from the already-validated managed-file terna:
        # a malformed terna fails closed here instead of degrading
        # into a default-chain session.
        for name in ("access_key_id", "secret_access_key", "session_token"):
            if not isinstance(meta.get(name), str) or not meta[name]:
                raise credentials_helper.CredentialsError(
                    "credentials-invalid")
        return _provisioned_boto3_session(
            boto3,
            aws_access_key_id=meta["access_key_id"],
            aws_secret_access_key=meta["secret_access_key"],
            aws_session_token=meta["session_token"],
            region_name=slot.REGION)
    if profile:
        return boto3.Session(profile_name=profile)
    return boto3.Session()


def _client_from_meta(meta, profile=None):
    """Build an S3 client from one already-validated snapshot.

    No helper/config re-read happens here: the snapshot terna is the
    only credential material the SDK sees. The client is associated
    with its generation only after the session/client exchange
    succeeded, so a failed build never records a generation no live
    client was actually built from.
    """
    global _LAST_CLIENT_GENERATION
    session = _helper_session(meta, profile)
    client = session.client(
        "s3", region_name=slot.REGION, config=_pinned_sdk_config(),
        **_verify_kwarg())
    _LAST_CLIENT_GENERATION = _generation_key(meta)
    return client


def _client(profile=None, expected_role=None, credentials_config=None,
            *, required=False, config_service=None, config_custody=None):
    meta = _provisioned_credentials(
        expected_role, credentials_config,
        required=required or credentials_config is not None,
        config_service=config_service, config_custody=config_custody)
    return _client_from_meta(meta, profile)


def _build_client(profile, expected_role, credentials_config=None,
                  *, meta=None, config_service=None, config_custody=None):
    """Build always through the provisioned-config route.

    With ``meta`` (the rotation refresher's single validated
    snapshot) the client is built from that snapshot alone -- the
    helper is not re-read during the swap. Without it, one fresh
    provisioned snapshot is taken. No TypeError retry with fewer
    arguments: a failing factory must propagate (the cycle aborts
    unavailable), never rebuild a default/alternate-config session.
    """
    if meta is not None:
        return _client_from_meta(meta, profile)
    return _client(profile, expected_role, credentials_config,
                   config_service=config_service,
                   config_custody=config_custody)


_UNSET = object()


def _rotation_refresher(expected_role, profile, rebuild, *,
                        credentials_config=None, required=False,
                        initial_key=_UNSET, config_service=None,
                        config_custody=None):
    """Before-cycle hook: rebuild the base client when credentials rotate.

    Used by ``poll-signal``, the continuous ``run`` loop and a
    provisioned ``poll``. The initial key is the generation the
    initial client was *built* with (captured by ``_client``), so a
    rotation landing before the first cycle is rebuilt before that
    cycle reads -- never recorded-and-forgotten. On a later change
    the generation is updated **only after** ``rebuild()`` succeeds:
    if the rebuild fails, the exception aborts the cycle as
    unavailable (no read happens with the old client) and the next
    cycle retries the exchange instead of silently keeping the
    stale session. A missing provisioned config is a no-op unless
    ``required``, where it fails closed.
    """
    seen = {"key": _LAST_CLIENT_GENERATION if initial_key is _UNSET
            else initial_key}

    def _rebuild_from_snapshot(meta):
        """Swap the client onto ``meta``; return its generation key.

        The snapshot is handed to the rebuild callback, which must
        build from it without re-reading the helper. Generation is
        associated with the client only after the swap succeeds.
        Legacy zero-argument rebuilds (offline doubles) are called
        as before; when such a rebuild records a new global
        generation through ``_client``, that recorded generation --
        the one actually used -- is adopted instead.
        """
        global _LAST_CLIENT_GENERATION
        key = _generation_key(meta)
        try:
            parameters = inspect.signature(rebuild).parameters
        except (TypeError, ValueError):
            parameters = {}
        accepts_meta = any(
            parameter.kind in (inspect.Parameter.VAR_POSITIONAL,
                               inspect.Parameter.POSITIONAL_ONLY,
                               inspect.Parameter.POSITIONAL_OR_KEYWORD)
            for parameter in parameters.values())
        if accepts_meta:
            rebuild(meta)
            return key
        before_global = _LAST_CLIENT_GENERATION
        rebuild()
        after_global = _LAST_CLIENT_GENERATION
        return after_global if (
            after_global is not None and after_global != before_global) \
            else key

    def before_cycle():
        meta = _provisioned_credentials(
            expected_role, credentials_config, required=required,
            config_service=config_service, config_custody=config_custody)
        if meta is None:
            if required:
                raise credentials_helper.CredentialsError(
                    "credentials-config-required")
            return
        key = _generation_key(meta)
        if seen["key"] is None:
            # The initial client's generation is unknown (no
            # generation was recorded for the client in hand): it
            # must never be silently adopted as current. Rebuild
            # onto the validated snapshot before any read; a failed
            # rebuild propagates (cycle unavailable, generation
            # still unknown) and is retried next cycle.
            seen["key"] = _rebuild_from_snapshot(meta)
            return
        if key != seen["key"]:
            # Associate generation<->client only after a successful
            # swap onto this snapshot: if it fails, the exception
            # aborts this cycle as unavailable with no read on the
            # old client, and the next cycle retries the exchange.
            seen["key"] = _rebuild_from_snapshot(meta)

    return before_cycle


def _default_session_policy_client_factory(host_id, profile=None,
                                           expected_role="executor",
                                           credentials_config=None,
                                           required=False,
                                           config_service=None,
                                           config_custody=None):
    """Lazy boto3-backed factory for the per-operation narrowed session.

    Nothing here runs until the runtime asks for a narrowed client for a
    concrete operation read from the slot. The provisioned-credentials
    helper is re-ensured (expected role ``executor``) exactly as for the
    base client, and the STS client is built from a session carrying
    the helper terna explicitly -- never the default chain. The
    factory then asks STS to impose the exact policy JSON (``Policy``
    parameter, recorded by test fakes). That is where this CLI's part
    ends: the Roles Anywhere signer alone does not enable the
    subsequent ``sts:AssumeRole`` either to happen or to carry that
    policy; effective enforcement needs a reviewed STS/broker provider
    that chains the signer session into the narrowed AssumeRole. That
    live provider remains an accreditation gate (runbook A-2/A-5,
    signer doc §2), never a silent fallback to the base client.
    """
    def factory(operation):
        import boto3
        meta = _provisioned_credentials(
            expected_role, credentials_config,
            required=required or credentials_config is not None,
            config_service=config_service, config_custody=config_custody)
        if meta is None and (required or credentials_config is not None):
            # Provisioned mode never falls back to a default-chain
            # session for STS/base: the runtime blocks the delivery
            # on this failure instead of using a wider client.
            raise credentials_helper.CredentialsError(
                "credentials-config-required")
        base_session = _helper_session(meta, profile)
        # Same pinned transport for STS and the narrowed S3 client:
        # no FIPS/dualstack variant, no configured endpoint URL, no
        # ambient proxy can be selected for either.
        config = _pinned_sdk_config()

        def sts_client_factory():
            return base_session.client(
                "sts", region_name=slot.REGION, config=config,
                **_verify_kwarg())

        def s3_client_factory(credentials):
            if meta is not None:
                _neutralize_aws_env()
            session = _provisioned_boto3_session(
                boto3,
                aws_access_key_id=credentials["AccessKeyId"],
                aws_secret_access_key=credentials["SecretAccessKey"],
                aws_session_token=credentials["SessionToken"],
                region_name=slot.REGION)
            return session.client(
                "s3", region_name=slot.REGION, config=config,
                **_verify_kwarg())

        return session_policy.narrowed_s3_client(
            operation, host_id=host_id,
            sts_client_factory=sts_client_factory,
            s3_client_factory=s3_client_factory)

    return factory


def _agent(args, client, now, *, session_policy_client_factory=None):
    host = identity.HostIdentity.load(args.registry)
    if session_policy_client_factory is None:
        credentials_config = getattr(args, "credentials_config", None)
        credentials_required = bool(
            credentials_config is not None
            or getattr(args, "stage_only", False)
            or getattr(args, "command", None) in ("run", "poll-signal"))
        session_policy_client_factory = (
            _default_session_policy_client_factory(
                host.host_id, getattr(args, "profile", None),
                credentials_config=credentials_config,
                required=credentials_required,
                config_service=("stage" if getattr(
                    args, "stage_only", False) else "executor")))
    local = state.LocalState(
        args.state_dir,
        signal_dir=getattr(args, "signal_dir", None),
        consumed_signal_dir=getattr(args, "consumed_signal_dir", None))
    # Shared state root<->executor: in root mode LocalState delivers every
    # file it creates/replaces to the owner fixed by provisioning on the
    # state directory itself (runbook §2.3, bakata-executor), so staging can
    # never strand root-owned 0600 custody. There is intentionally no CLI
    # flag for that delivery owner either.
    # Custody defaults stay root-only and on the shared production paths;
    # there is intentionally no flag to downgrade custody_uid. The lock,
    # journal, activation and backup checks default to the shared executor
    # custody (bakata_prod_release_executor) inside StageExecutor.
    # --no-stage (unprivileged poller/executor units) wires no stage
    # executor at all: release.stage is refused before any claim. The
    # privileged staging unit uses --stage-only instead (see Agent).
    if getattr(args, "no_stage", False):
        stage_executor = None
    else:
        stage_executor = stage.StageExecutor(
            client, host.host_id,
            releases_root=Path(args.releases_root),
            current=Path(args.current),
            policy_root=Path(args.policy_root or stage.DEFAULT_POLICY_ROOT),
            executor_package=Path(args.executor_package),
            operations_lock_path=Path(args.operations_lock),
            journal_path=Path(args.journal),
            activation_path=Path(args.activation),
            backups_root=Path(args.backups_root),
            monotonic=time.monotonic, utcnow=now)
    return runtime.Agent(
        host, slot.SlotReader(client, host.host_id),
        slot.ApprovalReader(client, host.host_id),
        claim.ClaimStore(client, host.host_id),
        local, receipt.ReceiptStore(client, host.host_id),
        lambda operation: observe.execute(
            operation, observe.ObservePaths(status_root=args.status_root,
                                            backup_evidence_root=args.backup_evidence),
            now=now()),
        now=now, monotonic=time.monotonic, stage_executor=stage_executor,
        stage_only=getattr(args, "stage_only", False),
        session_policy_client_factory=session_policy_client_factory)


def _utcnow():
    return dt.datetime.now(dt.timezone.utc)


def _run_poll_signal(args):
    """Signal-only mode: slot reader + local state, never an Agent.

    The S3 client is built once through ``_client`` (which ensures the
    provisioned credentials helper when configured). Before each cycle
    the helper is re-ensured; when the rotated credentials differ, the
    reader's client is rebuilt so a long-running poller never keeps
    using an expired 900 s session. No approval, claim, receipt or stage
    object is constructed on this path.
    """
    credentials_config = getattr(args, "credentials_config", None)
    if not credentials_config:
        raise credentials_helper.CredentialsError(
            "credentials-config-required")
    host = identity.HostIdentity.load(args.registry)
    local = state.LocalState(
        args.state_dir,
        signal_dir=getattr(args, "signal_dir", None),
        consumed_signal_dir=getattr(args, "consumed_signal_dir", None))
    _reset_client_generation()
    reader = slot.SlotReader(
        _build_client(args.profile, "poller", credentials_config,
                      config_service="poller"),
        host.host_id)
    signaler = poll_signal.PollSignaler(reader, local, now=_utcnow)
    before_cycle = _rotation_refresher(
        "poller", args.profile,
        lambda meta: setattr(reader, "client",
                             _build_client(args.profile, "poller",
                                           credentials_config, meta=meta)),
        credentials_config=credentials_config, required=True,
        config_service="poller")

    poll_signal.run_poll_signal(
        signaler, cycles=args.cycles, interval=args.interval,
        before_cycle=before_cycle,
        emit=lambda row: print(json.dumps(row, sort_keys=True), flush=True))
    return 0


def _signal_outcome_consumes(result, signal):
    """True when one poll outcome definitively consumes ``signal``.

    Definitive means the outcome can never need this wake-up again: the
    slot is now idle/suspended (or a guarded re-read proves a
    different valid effective VersionId, ``replaced``/``invalid``)
    proving replacement (the signaled delivery is gone), a poll-level
    invalid slot was successfully quarantined by version/hash AND
    its recorded version/digest cotejan the signal's (``invalid``
    processing of THIS signal -- the bare ``quarantined`` boolean
    alone never confirms it), an invalid/idle outcome whose
    recorded VersionId is a different valid version from the
    signal's (withdrawal by proven slot replacement, a distinct
    path from invalid processing; a digest-only difference on the
    same version never proves replacement), or the signaled operation reached
    a terminal record -- a published receipt
    (``succeeded``/``failed``/receipt-bearing ``blocked``), an already
    existing receipt (``done``), or a durable quarantine by version/hash
    (``quarantined``). Transient outcomes (``unavailable``, ``busy``,
    claim/local-state/receipt-read blocks without a receipt, ``skipped``
    for another unit's type) leave the signal unconsumed so a later
    start may retry; the Agent high-water/claim/entry invariants still
    guarantee at-most-once execution either way. Recoverable waits and
    transport failures -- ``operation-not-yet-valid``, slot/approval/
    receipt re-read timeouts, ambiguous claim/receipt publishes -- are
    ``blocked`` *without* a receipt by construction in the runtime, so
    they too leave the exact identity pending here (never quarantined
    into consumption); a receipt-bearing reconciliation outcome
    (``done``/``entry-already-consumed`` receipt) is what closes it.
    Operation-carrying outcomes are confirmed against the signal by
    their complete identity (host, epoch, sequence, operation, slot
    version/etag/sha256), never by ``operation_id`` alone.
    """
    if not isinstance(result, dict) or type(signal) is not dict:
        return False

    def _valid_version(value):
        try:
            envelope.opaque_version(value)
        except Exception:
            return False
        return True

    def _proven_replacement():
        # ONE replacement notion for invalid/idle/suspended/
        # replaced: a *different valid* VersionId PLUS an
        # accredited digest (64-hex of a complete read), both
        # accredited by the fixed-slot read that produced this
        # outcome, cotejado against the signal's VersionId. Same
        # version (with any digest, even a discordant one, or no
        # digest at all) proves nothing -- the slot may still
        # hold the signaled object -- and any insufficient
        # identity (missing/invalid version or digest on either
        # side) likewise keeps the rearm. Digest-only difference
        # is never replacement. MEDIA-4/MEDIA-3: EVERY outcome
        # that accredits replacement -- invalid, idle, suspended
        # or replaced -- is proven only by a COMPLETE read: an
        # accredited 64-hex digest must ride the outcome (an
        # absent/invalid/non-hex digest is a non-accredited read,
        # e.g. an excess/length-discordant body with sha256=None,
        # and is pending: it never closes the signal by
        # replacement, however distinct its VersionId).
        outcome_version = result.get("version_id")
        signal_version = signal.get("version_id")
        if not _valid_version(outcome_version) \
                or not _valid_version(signal_version):
            return False
        if not envelope._matches(result.get("sha256"), envelope.HEX64):
            return False
        return outcome_version != signal_version

    if result.get("state") in ("idle", "suspended", "replaced"):
        # Withdrawal by proven replacement ONLY (see above): bare
        # state names, same-version identities, missing/invalid
        # digests and insufficient identities all keep the rearm.
        # ``replaced`` is the runtime's guarded/post-prepare
        # re-read verdict naming a different VALID effective
        # VersionId with an accredited digest: it consumes by
        # this same replacement criterion, never as processing
        # of the signal.
        return _proven_replacement()
    if result.get("state") == "invalid":
        # Confirming processing of THIS signal by invalid demands
        # the complete recorded identity: outcome version AND
        # digest equal to the signal's, with the quarantine by
        # that exact pair confirmed. Anything else either proves
        # replacement (different VALID version: the signal is
        # withdrawn, a distinct path from processing) or proves
        # nothing (same version with discordant/missing digest, or
        # insufficient identity: keep the rearm, never consume on
        # the boolean alone).
        if (signal.get("version_id") is not None
                and signal.get("sha256") is not None
                and result.get("version_id") == signal.get("version_id")
                and result.get("sha256") == signal.get("sha256")):
            return result.get("quarantined") is True
        return _proven_replacement()
    if ("executed" in result and result.get("executed") is None
            and result.get("receipt") is None):
        # Unknown effect diagnostic with nothing sealed: never a
        # definitive consumption (the runtime stays pending and the
        # poller rearms instead of closing the signal over an
        # unproven never-ran/ran answer).
        return False
    if not (result.get("state") in ("succeeded", "failed", "done",
                                     "quarantined")
            or result.get("receipt") is not None):
        return False
    # Identity COMPLETA, never operation_id alone: the runtime
    # outcomes carry host/epoch/sequence/nonce plus the slot
    # version/etag/sha256 of the delivery they processed, and a
    # receipt row (unwrapped -- the published wrapper's version_id
    # is the *receipt* object's, never the slot's) carries the same
    # slot binding. Every identity field the signal carries must be
    # present in that candidate identity and equal; a result for
    # the same operation id under another slot version, sequence or
    # host cannot close this signal. A signal carrying only
    # operation_id (legacy/minimal doubles) compares on that field.
    candidate = {}
    for field in ("host_id", "host_epoch", "sequence", "operation_id",
                  "version_id", "etag", "sha256"):
        if result.get(field) is not None:
            candidate[field] = result[field]
    receipt_row = result.get("receipt")
    row = receipt_row.get("row") if type(receipt_row) is dict else None
    if type(row) is not dict and type(receipt_row) is dict \
            and "slot_version_id" in receipt_row:
        row = receipt_row
    if type(row) is dict:
        for src, dst in (("host_id", "host_id"),
                         ("host_epoch", "host_epoch"),
                         ("sequence", "sequence"),
                         ("operation_id", "operation_id"),
                         ("slot_version_id", "version_id"),
                         ("slot_sha256", "sha256")):
            if row.get(src) is not None:
                candidate.setdefault(dst, row[src])
    for field in ("host_id", "host_epoch", "sequence", "operation_id",
                  "version_id", "etag", "sha256"):
        if signal.get(field) is not None \
                and candidate.get(field) != signal[field]:
            return False
    return True


def _add_common(parser, *, suppress=False):
    """Shared options, accepted before or after the subcommand.

    The systemd units place them after ``poll``/``run``; operators may put
    them before. The subcommand copies use SUPPRESS defaults so a value
    given in either position wins and the other position stays untouched.
    """
    def default(value):
        return argparse.SUPPRESS if suppress else value

    # Not argparse-required: the value may legitimately appear after the
    # subcommand (as the systemd units pass it), which the main parser's
    # required check cannot see. main() enforces it for poll/run instead.
    parser.add_argument("--registry", default=default(None))
    parser.add_argument("--state-dir", default=default(state.DEFAULT_ROOT))
    parser.add_argument("--signal-dir", default=default(None),
                        help="shared signal directory (poller writes, "
                             "executor reads); default: inside state dir")
    parser.add_argument("--consumed-signal-dir", default=default(None),
                        help="shared consumed-confirmation directory "
                             "(executor writes, poller reads); "
                             "default: inside state dir")
    parser.add_argument("--status-root",
                        default=default(str(observe.ObservePaths.status_root)))
    parser.add_argument("--backup-evidence", default=default(None))
    parser.add_argument("--profile", default=default(None))
    parser.add_argument(
        "--credentials-config", default=default(None),
        help="absolute provisioned credentials config path; required "
             "for poll-signal/run/stage (the units always pass it, so "
             "an empty EnvironmentFile cannot annul the route); "
             "omitted only by an explicit manual poll")
    parser.add_argument("--releases-root", default=default(str(stage.RELEASES)))
    parser.add_argument("--current", default=default(str(stage.CURRENT)))
    parser.add_argument("--policy-root", default=default(None))
    parser.add_argument("--executor-package",
                        default=default(str(stage.EXECUTOR_PACKAGE)))
    parser.add_argument("--operations-lock", default=default(str(stage.OPS_LOCK)))
    parser.add_argument("--journal", default=default(str(stage.JOURNAL)))
    parser.add_argument("--activation", default=default(str(stage.ACTIVATION)))
    parser.add_argument("--backups-root",
                        default=default(str(stage.BACKUPS_ROOT)))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--no-stage", action="store_true",
                      default=default(False),
                      help="wire no stage executor (unprivileged units)")
    mode.add_argument("--stage-only", action="store_true",
                      default=default(False),
                      help="execute only release.stage; skip other types "
                           "without claiming or quarantining them")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    _add_common(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    poll = commands.add_parser("poll", help="run bounded poll cycles")
    _add_common(poll, suppress=True)
    poll.add_argument("--cycles", type=int, default=1)
    run = commands.add_parser("run", help="poll until stopped")
    _add_common(run, suppress=True)
    poll_signal_parser = commands.add_parser(
        "poll-signal",
        help="signal-only poller: read the slot, signal locally, never process")
    _add_common(poll_signal_parser, suppress=True)
    poll_signal_parser.add_argument(
        "--cycles", type=int, default=None,
        help="bounded cycles (default: until stopped, like run)")
    poll_signal_parser.add_argument(
        "--interval", type=float, default=None,
        help="seconds between successful cycles (default: 120 +/- 15)")
    status = commands.add_parser(
        "status",
        help="print local high-water without AWS (no --registry required)")
    _add_common(status, suppress=True)
    args = parser.parse_args(argv)
    if getattr(args, "no_stage", False) and getattr(args, "stage_only", False):
        parser.error("--no-stage and --stage-only are mutually exclusive")
    if args.command in ("poll", "run", "poll-signal") and not args.registry:
        parser.error("the following arguments are required: --registry")
    # Provisioned credentials by argument: poll-signal, run (combined
    # and root stage) and a stage poll must carry --credentials-config
    # (the units always pass it), so an empty EnvironmentFile value
    # can never degrade them to a default-chain session. Only an
    # explicit manual poll without the argument keeps the legacy
    # operator-session behaviour.
    credentials_config = getattr(args, "credentials_config", None)
    credentials_required = (
        args.command in ("poll-signal", "run")
        or (args.command == "poll" and getattr(args, "stage_only", False)))
    if credentials_required and not credentials_config:
        parser.error(
            "the following arguments are required: --credentials-config")
    if credentials_config == "":
        parser.error("--credentials-config must not be empty")
    if args.command == "poll-signal":
        if getattr(args, "stage_only", False):
            parser.error("poll-signal cannot be combined with --stage-only")
        if args.cycles is not None and args.cycles < 1:
            parser.error("--cycles must be a positive integer")
        if args.interval is not None and not (
                math.isfinite(args.interval) and args.interval > 0):
            parser.error("--interval must be positive")
    if args.command == "status":
        # By design status needs no --registry (main() only enforces it
        # for poll/run): it reads only local high-water, uses neither the
        # registry nor AWS. Unreadable custody is a clean error, not a
        # traceback.
        try:
            local = state.LocalState(args.state_dir)
            mark = local.high_water()
        except state.StateError as exc:
            print(json.dumps(
                {"error": str(exc) or "local-state-invalid"}, sort_keys=True))
            return 1
        print(json.dumps({"high_water": None if mark is None else {
            "host_epoch": mark[0], "sequence": mark[1]}}, sort_keys=True))
        return 0
    if args.command == "poll-signal":
        try:
            return _run_poll_signal(args)
        except credentials_helper.CredentialsError as exc:
            print(json.dumps({"error": exc.code}, sort_keys=True))
            return 1
    # Executor path-trigger gate (``poll`` only; ``run`` -- the combined
    # and root stage units -- is never signal-gated). Before any client,
    # session or Agent is built: a signal already named by the durable
    # consumed-signal mark is a closed no-op, and unreadable signal
    # custody fails closed. The consumed mark is read unconditionally
    # (BAJO-3), before the no-signal short-circuit below, so a corrupt
    # mark fails closed without touching S3 even when no signal file
    # exists; with no signal and no mark that read returns None and
    # the pre-existing manual ``poll`` contract (operator start in a
    # sandbox with no poller) is unchanged. The automatic ``.path``
    # unit never starts this unit without a signal change, so that
    # fall-through is manual-only.
    gate_local = None
    signal_snapshot = None
    if args.command == "poll":
        try:
            gate_local = state.LocalState(
                args.state_dir,
                signal_dir=getattr(args, "signal_dir", None),
                consumed_signal_dir=getattr(
                    args, "consumed_signal_dir", None))
            gate_local.consumed_signal()
            signal_snapshot = gate_local.local_signal()
            if signal_snapshot is not None and gate_local.signal_consumed(
                    signal_snapshot):
                print(json.dumps(
                    {"state": "skipped",
                     "reason": "signal-already-consumed",
                     "operation_id": signal_snapshot["operation_id"],
                     "executed": False}, sort_keys=True))
                return 0
        except state.StateError as exc:
            print(json.dumps(
                {"error": str(exc) or "local-state-invalid"}, sort_keys=True))
            return 1
    _reset_client_generation()
    # The signer-config custody service for this unit: the root
    # stage unit is its own service (root:root 0600); every other
    # executor path is the bakata-executor service.
    config_service = "stage" if getattr(
        args, "stage_only", False) else "executor"
    try:
        client = _build_client(args.profile, "executor", credentials_config,
                               config_service=config_service)
    except credentials_helper.CredentialsError as exc:
        print(json.dumps({"error": exc.code}, sort_keys=True))
        return 1
    agent = _agent(args, client, _utcnow)
    reader = agent.slot
    if args.command == "poll":
        # Provisioned poll (the executor unit always passes
        # --credentials-config) renews before each cycle exactly like
        # run; an explicit manual poll without config stays legacy.
        provisioned_poll = bool(
            credentials_config
            or os.environ.get(CREDENTIALS_CONFIG_ENV))
        poll_before_cycle = _rotation_refresher(
            "executor", args.profile,
            lambda meta: setattr(reader, "client",
                                 _build_client(args.profile, "executor",
                                               credentials_config,
                                               meta=meta)),
            credentials_config=credentials_config,
            required=provisioned_poll,
            config_service=config_service) if provisioned_poll else None
        poll_kwargs = {}
        if poll_before_cycle is not None:
            poll_kwargs["before_cycle"] = poll_before_cycle
        results = slot.run_poll(reader, agent.process, cycles=max(1, args.cycles),
                                invalid=agent.quarantine_invalid,
                                **poll_kwargs)
        for row in results:
            print(json.dumps(row, sort_keys=True))
        # Record consumption of the signal snapshot taken at the gate,
        # only on a definitive outcome (see _signal_outcome_consumes).
        # ``signal.json`` is deliberately left untouched: deleting or
        # replacing it would itself fire PathChanged and loop the
        # ``.path`` unit, while the PollSignaler rewrites it only while
        # this exact identity stays current and unconsumed (the rearm)
        # and this mark makes a re-fire a no-op. Recoverable outcomes
        # write no mark: the identity stays pending and the poller's
        # next rearm re-triggers this unit.
        if signal_snapshot is not None and gate_local is not None and any(
                _signal_outcome_consumes(row, signal_snapshot)
                for row in results):
            try:
                gate_local.mark_signal_consumed(
                    signal_snapshot, _utcnow().isoformat())
            except state.StateError:
                print(json.dumps(
                    {"error": "signal-consumption-record-failed"},
                    sort_keys=True))
                return 1
        return 0

    def report(delivery):
        row = agent.process(delivery)
        print(json.dumps(row, sort_keys=True), flush=True)
        return row

    # Continuous ``run`` (combined agent and the root stage unit):
    # renew the provisioned credentials before every cycle and swap
    # the base slot client when they rotate, so a long-running unit
    # never keeps reading with the expired initial 900 s session.
    # The narrowed per-operation factory re-ensures on every delivery
    # as well. ``--stage-only`` stays stage-only throughout.
    before_cycle = _rotation_refresher(
        "executor", args.profile,
        lambda meta: setattr(reader, "client",
                             _build_client(args.profile, "executor",
                                           credentials_config, meta=meta)),
        credentials_config=credentials_config, required=True,
        config_service=config_service)
    slot.run_poll(reader, report, cycles=None,
                  invalid=agent.quarantine_invalid,
                  before_cycle=before_cycle)
    return 0


if __name__ == "__main__":
    sys.exit(main())

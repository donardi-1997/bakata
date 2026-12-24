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
slot reads; after an operation is read from the slot, the runtime binds
the exact delivery pins to the configured session-policy client factory
and uses the returned client for every approval/claim/receipt/artifact/latch
access. In provisioned broker mode the factory asks the root host-local
STS broker for ``operation`` and reads the broker-written managed file
(no STS client or base signer session is built); if the broker/socket/
peer/pins/policy or STS fails, the factory fails and the runtime blocks
the delivery without claiming or executing -- it never falls back to the
wider base client for executor access. The legacy STS-provider factory is
only reachable through explicit manual ``--legacy-manual`` outside
approved units (BROKER-D14/D-17 pending Sol MAX). The service
credentials config path is passed **by CLI argument**
(``--credentials-config``): the accredited units always pass it
(``poll-signal``, executor ``poll``, combined ``run`` and the root
stage ``run --stage-only``), so an empty or hostile
``EnvironmentFile`` entry cannot annul the route an ``Environment=``
line fixes -- when the argument is present it wins over the
``BAKATA_HOST_AGENT_CREDENTIALS_CONFIG`` environment variable, and
when it is required and absent the CLI fails closed before building
any client. Only an explicit manual ``poll`` with ``--legacy-manual``
and no provisioned config may use the legacy operator session. The
validated terna from the broker-written 0600 file is passed
*explicitly* to every boto3 ``Session`` (base S3 and narrowed S3)
whenever a provisioned config is in force -- never the default chain.
``AWS_DEFAULT_PROFILE``/``AWS_PROFILE``, the environment/container/
web-identity credential sources and every endpoint/CA-bundle
override (``AWS_ENDPOINT_URL*``/``AWS_CA_BUNDLE``) are neutralized,
and *both* SDK files (``AWS_SHARED_CREDENTIALS_FILE`` and
``AWS_CONFIG_FILE``) are pinned to the empty device file so botocore
can never re-read the helper path behind the validated snapshot;
IMDS stays disabled. A missing or custody-invalid managed pair is an
error with no fallback. In ``run``/``poll-signal`` (and provisioned
``poll``) the base slot client is renewed before each cycle when the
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

import host_agent_broker_client as broker_client
import host_agent_catalog as catalog
import host_agent_claim as claim
import host_agent_credentials as credentials_helper
import host_agent_envelope as envelope
import host_agent_identity as identity
import host_agent_install as install
import host_agent_observe as observe
import host_agent_poll_signal as poll_signal
import host_agent_receipt as receipt
import host_agent_rollback as rollback
import host_agent_runtime as runtime
from host_agent_sdk import pinned_config as _pinned_sdk_config
from host_agent_sdk import provisioned_session as _provisioned_boto3_session
from host_agent_sdk import verify_kwarg as _verify_kwarg
import host_agent_session_policy as session_policy
import host_agent_slot as slot
import host_agent_stage as stage
import host_agent_state as state

CREDENTIALS_CONFIG_ENV = "BAKATA_HOST_AGENT_CREDENTIALS_CONFIG"
# ALTA 6: --legacy-manual is only for non-provisioned hosts. Any of these
# provisioned-host markers (broker socket/config, root marker, broker
# client configs) forbids the legacy boto3 chain in the installed CLI.
BROKER_SOCKET_PATH = "/run/bakata-host-agent-sts-broker/sts.sock"
BROKER_CONFIG_PATH = "/etc/bakata/host-agent-broker/broker.json"
BROKER_PROVISIONED_MARKER = "/etc/bakata/host-agent-broker/provisioned"
LEGACY_MANUAL_GATE_PATHS = (
    BROKER_SOCKET_PATH,
    BROKER_CONFIG_PATH,
    BROKER_PROVISIONED_MARKER,
    "/etc/bakata/host-agent/credentials-poller.json",
    "/etc/bakata/host-agent/credentials-executor.json",
    "/etc/bakata/host-agent/credentials-stage.json",
)


def provisioned_host_detected(paths=None):
    """True when any provisioned-host marker exists or is unreadable.

    Only ``FileNotFoundError`` proves absence. ``os.path.lexists`` silently
    returned False on every OSError (e.g. PermissionError from the real
    poller UID under a root:root 0700 parent), so the gate must use explicit
    ``os.lstat`` and treat any other error as uncertainty that BLOCKS the
    legacy path.
    """
    candidates = LEGACY_MANUAL_GATE_PATHS if paths is None else paths
    if paths is None:
        # Include the current module constants too, so tests/operator code
        # patching BROKER_SOCKET_PATH/BROKER_CONFIG_PATH are honored.
        candidates = tuple(dict.fromkeys((
            *candidates, BROKER_SOCKET_PATH, BROKER_CONFIG_PATH,
            BROKER_PROVISIONED_MARKER)))
    for path in candidates:
        try:
            os.lstat(path)
        except FileNotFoundError:
            continue
        except OSError:
            return True
        return True
    return False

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


def _provisioned_credentials(expected_role=None, credentials_config=None,
                             *, required=False, config_service=None,
                             config_custody=None, purpose="slot",
                             operation=None, pins=None, now=None):
    """Ensure one validated credential snapshot for ``expected_role``.

    ``credentials_config`` (the CLI argument the units always pass)
    takes precedence over the environment variable, so an empty
    ``EnvironmentFile`` value can never annul the provisioned route.
    With ``required`` (poll-signal/run/stage, or any explicit argument)
    a missing/empty config raises instead of returning ``None``. The
    route is selected by the validated config schema:

    - ``bakata-host-agent-broker-client-v1``: ask the root host-local
      STS broker (``slot.read`` or ``operation`` with pins) and read the
      broker-written 0600 pair; the config carries no signer material.
    - ``bakata-host-agent-credentials-v1``: BROKER-D17 (pendiente Sol
      MAX) legacy helper seam accepted only with an explicit test/manual
      ``config_custody`` pin; production service routes fail closed on it.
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
    if purpose not in ("slot", "operation"):
        raise credentials_helper.CredentialsError(
            "invalid-provisioned-config")
    config_path = credentials_config
    if config_path is None:
        config_path = os.environ.get(CREDENTIALS_CONFIG_ENV)
    if not config_path:
        if required:
            raise credentials_helper.CredentialsError(
                "credentials-config-required")
        return None
    # Service route: the config's fstat must carry the exact documented
    # custody of THIS service (``poller``/``executor``/``stage``;
    # derived from the expected role when the caller does not name the
    # stage service explicitly). The effective-uid manual exception
    # never applies here; an explicit ``config_custody`` triple is the
    # manual/test pin only.
    if config_service is not None and config_service not in (
            "poller", "executor", "stage"):
        raise credentials_helper.CredentialsError(
            "invalid-provisioned-config")
    service = config_service or {
        "poller": "poller", "executor": "executor"}.get(expected_role)
    config = credentials_helper.load_config(
        config_path, service=service, config_custody=config_custody)
    if config.get("schema") == broker_client.CLIENT_CONFIG_SCHEMA:
        try:
            if purpose == "slot":
                return broker_client.ensure_slot_credentials(
                    config, expected_role=expected_role, now=now,
                    service=service)
            if operation is None or pins is None:
                raise credentials_helper.CredentialsError("invalid-request")
            return broker_client.ensure_operation_credentials(
                config, operation, pins, expected_role=expected_role,
                now=now, service=service)
        except credentials_helper.CredentialsError:
            raise
    if type(operation) is dict and operation.get("type") == catalog.RELEASE_INSTALL:
        raise credentials_helper.CredentialsError("broker-config-required")
    # Legacy v1 signer helper: only the explicit test/manual custody pin
    # reaches this branch; the service route above requires broker-client.
    # BROKER-D14/D17 (pendiente Sol MAX): the provisioned-host gate lives in
    # this common v1 dispatch BEFORE ensure_credentials (with or without the
    # explicit --legacy-manual flag, and also for explicit test custody).
    if provisioned_host_detected():
        raise credentials_helper.CredentialsError(
            "legacy-manual-forbidden-on-provisioned-host")
    if config_custody is None:
        raise credentials_helper.CredentialsError(
            "invalid-provisioned-config")
    _neutralize_aws_env()
    meta = credentials_helper.ensure_credentials(
        config, role=expected_role)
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


def _client_from_meta(meta, profile=None, *, record_generation=True):
    """Build an S3 client from one already-validated snapshot.

    No helper/config re-read happens here: the snapshot terna is the
    only credential material the SDK sees. The base client's generation
    is associated only after the session/client exchange succeeded, so a
    failed build never records a generation no live client was actually
    built from. Per-operation narrowed clients pass
    ``record_generation=False`` so they do not disturb the base slot
    client's rotation generation.
    """
    global _LAST_CLIENT_GENERATION
    session = _helper_session(meta, profile)
    client = session.client(
        "s3", region_name=slot.REGION, config=_pinned_sdk_config(),
        **_verify_kwarg())
    if record_generation:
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


class _SessionPolicyClientFactory:
    """Per-operation narrowed S3 client factory for the runtime.

    In provisioned broker mode the factory binds the exact delivery
    pins (``bind_delivery``), asks the broker for ``operation`` and
    reads the broker-written managed file; it never builds an STS client.
    BROKER-D14 (pendiente Sol MAX): the legacy STS-provider path is kept
    only behind the explicit manual ``legacy_manual`` flag or an
    explicitly pinned v1 test/manual config; production routes have no
    STS client construction. BROKER-D18: pins/operation/window are
    enforced by the broker, never by a client-built Policy.
    """

    def __init__(self, host_id, profile=None, expected_role="executor",
                 credentials_config=None, required=False,
                 config_service=None, config_custody=None,
                 legacy_manual=False):
        self.host_id = host_id
        self.profile = profile
        self.expected_role = expected_role
        self.credentials_config = credentials_config
        self.required = required
        self.config_service = config_service
        self.config_custody = config_custody
        self.legacy_manual = legacy_manual
        self._slot_pins = None

    def bind_delivery(self, delivery):
        if delivery is None:
            self._slot_pins = None
            return
        try:
            self._slot_pins = {"version_id": delivery.version_id,
                               "sha256": delivery.sha256,
                               "etag": delivery.etag}
        except Exception:
            self._slot_pins = None

    def _pins_for(self, operation):
        if self._slot_pins is None or type(operation) is not dict:
            raise credentials_helper.CredentialsError("invalid-request")
        approval = operation.get("approval")
        if type(approval) is not dict:
            raise credentials_helper.CredentialsError("invalid-request")
        return {"slot": dict(self._slot_pins),
                "approval": {"version_id": approval.get("version_id"),
                             "sha256": approval.get("sha256")}}

    def __call__(self, operation):
        # ALTA 6: gate the legacy path at the factory entry before any
        # helper/config/signer/boto3 work. Unreadable markers block too.
        if self.legacy_manual and provisioned_host_detected():
            raise session_policy.SessionPolicyUnavailable(
                "legacy-manual-forbidden-on-provisioned-host")
        broker_only = (type(operation) is dict
                       and operation.get("type") == catalog.RELEASE_INSTALL)
        credentials_config = self.credentials_config \
            or os.environ.get(CREDENTIALS_CONFIG_ENV)
        if not credentials_config:
            if self.legacy_manual and not broker_only:
                return self._legacy_sts(operation, None)
            raise session_policy.SessionPolicyUnavailable(
                "credentials-config-required")
        pins = None
        try:
            if self._slot_pins is not None:
                pins = self._pins_for(operation)
            meta = _provisioned_credentials(
                self.expected_role, credentials_config,
                required=self.required or credentials_config is not None,
                config_service=self.config_service,
                config_custody=self.config_custody,
                purpose="operation", operation=operation, pins=pins)
        except credentials_helper.CredentialsError as exc:
            if (exc.code == "invalid-provisioned-config"
                    and self.legacy_manual and not broker_only):
                return self._legacy_sts(operation, None)
            raise session_policy.SessionPolicyUnavailable(exc.code) from None
        if meta is None:
            raise session_policy.SessionPolicyUnavailable(
                "credentials-config-required")
        if meta.get("source") == "sts-broker":
            try:
                return _client_from_meta(
                    meta, self.profile, record_generation=False)
            except credentials_helper.CredentialsError as exc:
                raise session_policy.SessionPolicyUnavailable(exc.code) \
                    from None
        if broker_only:
            raise session_policy.SessionPolicyUnavailable("broker-config-required")
        return self._legacy_sts(operation, meta)

    def _legacy_sts(self, operation, meta):
        """Legacy STS-provider path (explicit manual/test v1 seam only)."""
        if provisioned_host_detected():
            raise session_policy.SessionPolicyUnavailable(
                "legacy-manual-forbidden-on-provisioned-host")
        import boto3
        if meta is None:
            _neutralize_aws_env()
        base_session = _helper_session(meta, self.profile)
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
            operation, host_id=self.host_id,
            sts_client_factory=sts_client_factory,
            s3_client_factory=s3_client_factory)


def _default_session_policy_client_factory(host_id, profile=None,
                                           expected_role="executor",
                                           credentials_config=None,
                                           required=False,
                                           config_service=None,
                                           config_custody=None,
                                           legacy_manual=False):
    """Return the fail-closed per-operation client factory.

    Production provisioned mode goes through the broker client
    (``host_agent_broker_client``): the factory requests the exact
    operation with pins and builds its S3 client from the managed
    credential file. No STS client or base signer session is built.
    Without broker config (and without the explicit manual
    ``legacy_manual`` flag) it fails closed.
    """
    return _SessionPolicyClientFactory(
        host_id, profile, expected_role=expected_role,
        credentials_config=credentials_config, required=required,
        config_service=config_service, config_custody=config_custody,
        legacy_manual=legacy_manual)


def _agent(args, client, now, *, session_policy_client_factory=None):
    host = identity.HostIdentity.load(args.registry)
    if session_policy_client_factory is None:
        credentials_config = getattr(args, "credentials_config", None)
        credentials_required = bool(
            credentials_config is not None
            or getattr(args, "stage_only", False)
            or getattr(args, "install_only", False)
            or getattr(args, "command", None) in ("run", "poll-signal"))
        session_policy_client_factory = (
            _default_session_policy_client_factory(
                host.host_id, getattr(args, "profile", None),
                credentials_config=credentials_config,
                required=credentials_required,
                config_service=("stage" if (getattr(
                    args, "stage_only", False) or getattr(
                        args, "install_only", False)) else "executor"),
                legacy_manual=bool(getattr(args, "legacy_manual", False))))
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
    if getattr(args, "no_stage", False) or getattr(args, "install_only", False):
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
    # release.install shares the production operations custody but reads its
    # coordination paths from the read-only deploy binding. Runtime binds
    # the broker's install session; the exact-slot base client never serves
    # latch I/O.
    install_executor = None
    if not getattr(args, "no_stage", False) and not getattr(args, "stage_only", False):
        install_executor = install.InstallExecutor(
            None, host.host_id, state=local,
            binding_path=Path(getattr(
                args, "deploy_binding", install.DEFAULT_BINDING)),
            policy_root=Path(args.policy_root or stage.DEFAULT_POLICY_ROOT),
            executor_package=Path(args.executor_package),
            monotonic=time.monotonic, utcnow=now)
    return runtime.Agent(
        host, slot.SlotReader(client, host.host_id),
        slot.ApprovalReader(client, host.host_id, now=now),
        claim.ClaimStore(client, host.host_id),
        local, receipt.ReceiptStore(client, host.host_id),
        lambda operation: observe.execute(
            operation, observe.ObservePaths(
                status_root=Path(args.status_root),
                backup_evidence_root=(None if args.backup_evidence is None
                                      else Path(args.backup_evidence))),
            now=now()),
        now=now, monotonic=time.monotonic, stage_executor=stage_executor,
        install_executor=install_executor,
        stage_only=getattr(args, "stage_only", False),
        install_only=getattr(args, "install_only", False),
        skip_install=getattr(args, "no_stage", False),
        session_policy_client_factory=session_policy_client_factory)


def _utcnow():
    return dt.datetime.now(dt.timezone.utc)


def _print_startup_blocked(exc):
    """Unified startup credential failure outcome (ALTA 6).

    Matches the per-operation runtime result: blocked with reason
    ``session-policy-unavailable`` and no session/client constructed. The
    transport/detail code is kept in ``error`` for diagnostics, never as
    the primary outcome.
    """
    row = {
        "state": "blocked",
        "reason": "session-policy-unavailable",
        "error": getattr(exc, "code", None) or "credentials-unavailable",
        "executed": False,
        "operation_id": None,
        "receipt": None,
    }
    print(json.dumps(row, sort_keys=True))
    return 1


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


def _run_rollback_release(args, now=None):
    """Host side of a rollback release: local recovery plus Control evidence.

    No S3 client, credentials, slot, claim, receipt or latch is touched, the
    installer is never invoked and no correlation id is read or consumed: the
    executor finishes the journal under the shared operations lock and prints
    the exact ``bakata-control-pull-host-recovery-evidence-v1`` row that
    Control validates and signs into the rollback release.
    """
    host = identity.HostIdentity.load(args.registry)
    executor = rollback.RollbackExecutor(
        host.host_id,
        binding_path=Path(getattr(
            args, "deploy_binding", install.DEFAULT_BINDING)),
        utcnow=now or _utcnow)
    try:
        result = executor.execute(
            correlation_id=args.correlation_id,
            operation_id=args.operation_id,
            observer=args.observer)
    except rollback.RollbackBlocked as exc:
        row = {"state": "blocked", "reason": str(exc)}
    else:
        row = {"state": "recovered", "journal_state": result.journal_state,
               "pointer_reverted": result.pointer_reverted,
               "marker_removed": result.marker_removed,
               "evidence": result.evidence}
    print(json.dumps(row, sort_keys=True), flush=True)
    return 0 if row["state"] == "recovered" else 2


def _run_reconcile_install(args, now=None):
    """Local-only reconciliation of an interrupted pull install.

    No S3 client, credentials, slot, claim, receipt or latch is touched, the
    installer is never invoked and no correlation is read or consumed: the
    executor's ``recover()`` runs under the shared operations lock and the
    marker is removed only after the rolled-back journal and pointer verify.
    A non-determinable state exits 2 and leaves journal and marker blocking.
    """
    host = identity.HostIdentity.load(args.registry)
    executor = install.InstallExecutor(
        None, host.host_id, state=state.LocalState(args.state_dir),
        binding_path=Path(getattr(
            args, "deploy_binding", install.DEFAULT_BINDING)),
        policy_root=Path(args.policy_root or stage.DEFAULT_POLICY_ROOT),
        executor_package=Path(args.executor_package),
        monotonic=time.monotonic, utcnow=now or _utcnow)
    try:
        row = executor.reconcile()
    except stage.StageError as exc:
        reason = str(exc)
        row = {"state": "blocked",
               "reason": reason if reason in install.BLOCKED_REASONS
               else "install-blocked"}
    print(json.dumps(row, sort_keys=True), flush=True)
    return 0 if row["state"] in ("clean", "reconciled") else 2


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
    parser.add_argument(
        "--deploy-binding",
        default=default(str(install.DEFAULT_BINDING)),
        help="read-only production deploy adapter binding (releases "
             "root and coordination paths for release.install)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--no-stage", action="store_true",
                      default=default(False),
                      help="wire no stage/install executor (unprivileged units)")
    mode.add_argument("--stage-only", action="store_true",
                      default=default(False),
                      help="execute only release.stage; skip other types "
                           "without claiming or quarantining them")
    mode.add_argument("--install-only", action="store_true",
                      default=default(False),
                      help="execute only release.install; skip other types "
                           "without claiming or quarantining them")
    # BROKER-D14/D-17 (pendiente Sol MAX): the legacy manual operator
    # path (no broker/credentials config) is only reachable when
    # explicitly requested outside provisioned host units.
    parser.add_argument(
        "--legacy-manual", action="store_true", default=default(False),
        help="explicit legacy manual operator route without credentials "
             "config (never used by approved units)")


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
    reconcile_parser = commands.add_parser(
        "reconcile-install",
        help="reconcile a journal/marker left by an interrupted install "
             "(local only: no AWS, no installer, no CID consumption)")
    _add_common(reconcile_parser, suppress=True)
    rollback_parser = commands.add_parser(
        "rollback-release",
        help="execute the Host side of a pull rollback release and print "
             "bakata-control-pull-host-recovery-evidence-v1 (local only: no "
             "AWS, no installer, no CID consumption, no latch write)")
    _add_common(rollback_parser, suppress=True)
    rollback_parser.add_argument("--correlation-id", required=True)
    rollback_parser.add_argument("--operation-id", required=True)
    rollback_parser.add_argument("--observer", required=True)
    status = commands.add_parser(
        "status",
        help="print local high-water without AWS (no --registry required)")
    _add_common(status, suppress=True)
    args = parser.parse_args(argv)
    if getattr(args, "no_stage", False) and (
            getattr(args, "stage_only", False)
            or getattr(args, "install_only", False)):
        parser.error("--no-stage cannot be combined with --stage-only/--install-only")
    if getattr(args, "stage_only", False) and getattr(args, "install_only", False):
        parser.error("--stage-only and --install-only are mutually exclusive")
    if args.command in ("poll", "run", "poll-signal",
                        "reconcile-install", "rollback-release") \
            and not args.registry:
        parser.error("the following arguments are required: --registry")
    if args.command == "reconcile-install":
        if (getattr(args, "no_stage", False)
                or getattr(args, "stage_only", False)
                or getattr(args, "install_only", False)):
            parser.error("reconcile-install takes no executor mode flags")
        try:
            return _run_reconcile_install(args)
        except (state.StateError, ValueError) as exc:
            print(json.dumps({"state": "blocked", "reason": "local-state-invalid",
                              "error": str(exc) or "local-state-invalid"},
                             sort_keys=True))
            return 1
    if args.command == "rollback-release":
        if (getattr(args, "no_stage", False)
                or getattr(args, "stage_only", False)
                or getattr(args, "install_only", False)):
            parser.error("rollback-release takes no executor mode flags")
        try:
            return _run_rollback_release(args)
        except (state.StateError, ValueError) as exc:
            print(json.dumps({"state": "blocked", "reason": "local-state-invalid",
                              "error": str(exc) or "local-state-invalid"},
                             sort_keys=True))
            return 1
    # Provisioned credentials by argument: poll-signal, run (combined
    # and root stage) and a stage poll must carry --credentials-config
    # (the units always pass it), so an empty EnvironmentFile value
    # can never degrade them to a default-chain session. Only an
    # explicit manual poll without the argument keeps the legacy
    # operator-session behaviour.
    credentials_config = getattr(args, "credentials_config", None)
    credentials_required = (
        args.command in ("poll-signal", "run")
        or (args.command == "poll" and (
            getattr(args, "stage_only", False)
            or getattr(args, "install_only", False))))
    if getattr(args, "legacy_manual", False) and provisioned_host_detected():
        parser.error(
            "--legacy-manual is forbidden on a provisioned host (broker "
            "socket/config or credential config present)")
    if getattr(args, "legacy_manual", False) and (
            args.command in ("poll-signal", "run") or credentials_config):
        parser.error(
            "--legacy-manual is only for manual poll without credentials "
            "config outside provisioned hosts")
    if credentials_required and not credentials_config:
        parser.error(
            "the following arguments are required: --credentials-config")
    if args.command == "poll" and not credentials_config \
            and not getattr(args, "legacy_manual", False):
        parser.error(
            "the following arguments are required: --credentials-config "
            "(or explicit --legacy-manual for manual operator runs)")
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
            return _print_startup_blocked(exc)
    # Executor path-trigger gate (``poll`` only; the root install
    # oneshot reads the slot directly). Before any client,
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
    if args.command == "poll" and not args.install_only:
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
    # stage/install units are their own service (root:root 0600); every
    # other executor path is the bakata-executor service.
    root_unit = (getattr(args, "stage_only", False)
                 or getattr(args, "install_only", False))
    config_service = "stage" if root_unit else "executor"
    try:
        client = _build_client(args.profile, "executor", credentials_config,
                               config_service=config_service)
    except credentials_helper.CredentialsError as exc:
        return _print_startup_blocked(exc)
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
        if signal_snapshot is not None:
            poll_kwargs["adjudicate"] = lambda read: agent.process_signal(signal_snapshot, read)
        results = slot.run_poll(reader, agent.process, cycles=max(1, args.cycles),
                                invalid=agent.quarantine_invalid,
                                **poll_kwargs)
        for row in results:
            print(json.dumps(row, sort_keys=True))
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

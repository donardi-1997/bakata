"""Composition of existing isolated reader/security primitives for the census.

No provider or credential access on import. The coordinator reserves budget and
holds its exclusive lock; a separate worker owns reader activation while the
parent supervises and tears down only that window's Docker/network resources.
"""
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys
import time
from types import ModuleType

from .catalog_census_coordinator import (
    ROOT, POLICY, KEY, SWEEP_START_SCHEMA, adopt_windows,
    ledger as coordinator_ledger, materialize_window, reconcile_active, tick,
    verify_pristine_claim, verify_sweep_claim, _plan_from_ledger,
)
from .dropify_bridge import BridgeArchive, decode
from .dropify_capture import durable, read_record
from .research_credentials import SecretBinding
from .research_live_egress import EgressBinding
from .research_live_egress_lifecycle import EgressLifecycle, restore
from .research_live_guarded_boot import boot_guarded_proxy, ProxyDnsGuard
from .research_live_historical_stop import production as historical_stops
from .research_live_host_firewall import DenyAdapter
from .research_live_kernel_lease import KernelLease
from .research_live_launcher import DockerPageLauncher, preflight
from .research_live_lease_verify import inspect_lease
from .research_live_pilot import PilotLedger
from .research_live_recovery import load_binding, cleanup_private_files
from .research_live_resources import COMPACT_LAB, require_capacity
from .research_live_shape import ShapePlan, ShapeDocker, stage_shape
from .research_live_shape_boot import boot_shape, PrivateDnsGuard
from .research_live_stop import EmergencyStop, command, load_intent
from .research_live_supervisor import DockerRuntime, supervise, terminate_child
from .research_live_credential_delivery import ADMISSION_SCHEMA, binding_ref, delivery
from . import research_reader_identity as reader
from .research_reader_window import _reader_window, control_identity, verify_active_window
from .storage import encode
from .boot_receipt import verify as verify_boot_receipt
from .boot_identity_observations import resolve as resolve_boot_identity
from .wordpress_runtime import WORDPRESS_PLUGIN_MOUNT, select_wordpress_container
from .research_live_census_boot import (stops as recurring_stops, verify_installation as verify_boot_stop,
                                        protected_file)

CONFIG = Path("/etc/bakata/research/catalog-census-controller.json")


def _release_root():
    """Locate the checkout or release without assuming a fixed depth."""
    path = Path(__file__).resolve()
    for parent in path.parents:
        if (parent/"infra/research-worker").is_dir():
            return parent
    return path.parent


RELEASE_ROOT = _release_root()
PUBLISHER = RELEASE_ROOT/"infra/research-worker/catalog-census-publication.php"
CONTROL_PKI = Path("/etc/bakata/research/catalog-controller-identity/client")
RESEARCH_STATE = Path("/var/lib/bakata-research")
STOCK_STOP = RESEARCH_STATE/"live-egress-stock-pilot-069c6f9"
STOCK_DROP = Path("/etc/systemd/system/bakata-live-egress-stop.service.d/25-stock-pilot-069c6f9.conf")
STOCK_STOP_SHA = "93fa9b92649614d7dab6bb54fdb2d486400801326cd585f32cd5c92e5c23804c"
STOCK_DROP_SHA = "6bde058caeb1fa3c16668456bdf941a9ad441dd6239e2393980a8fc794b3fc3b"
SECRET = SecretBinding(
    "arn:aws:secretsmanager:us-east-1:765761474007:secret:bakata/research/dropify/intelligence-38PitQ",
    "d1f4c18f9a1503feac4cc72c575c02bd", "765761474007", "1")
SERVICES = {
    "sts": "https://sts.us-east-1.amazonaws.com",
    "secretsmanager": "https://secretsmanager.us-east-1.amazonaws.com",
    "rolesanywhere": "https://rolesanywhere.us-east-1.amazonaws.com",
    "scheduler": "https://scheduler.us-east-1.amazonaws.com",
}
CONFIG_KEYS = {"schema", "controller_role_arn", "controller_profile_arn",
    "controller_anchor_arn", "provider_ipv4", "images", "network_third_octet",
    "full_ci", "source_sha"}


def controller_config(path=CONFIG):
    path = Path(path)
    info = path.lstat()
    if (path.resolve() != path or not path.is_file() or info.st_uid != 0 or info.st_gid != 0
            or info.st_nlink != 1 or info.st_mode & 0o777 != 0o600 or info.st_size > 8192):
        raise ValueError("Root-only controller configuration required")
    data = json.loads(read_record(path, 8192))
    if set(data) != CONFIG_KEYS or data["schema"] != "bakata-catalog-census-controller-v1":
        raise ValueError("Reviewed exact controller configuration required")
    if data["controller_role_arn"] != "arn:aws:iam::765761474007:role/BakataIntelligenceCatalogCensusController":
        raise ValueError("Controller role mismatch")
    for key, tail in (("controller_profile_arn", "profile/"),
                      ("controller_anchor_arn", "trust-anchor/")):
        if not isinstance(data[key], str) or not re.fullmatch(
                r"arn:aws:rolesanywhere:us-east-1:765761474007:"+tail+r"[0-9a-f-]{36}", data[key]):
            raise ValueError("Controller scope mismatch")
    from .research_egress import AUTHORITY, approved_destination
    images = data["images"]
    if (not isinstance(images, dict) or set(images) != {"worker", "database", "proxy"}
            or len(set(images.values())) != 3
            or any(type(value) is not str or not re.fullmatch(r"sha256:[0-9a-f]{64}", value) for value in images.values())
            or approved_destination("CONNECT", AUTHORITY, [data["provider_ipv4"]]) != (data["provider_ipv4"],)
            or type(data["network_third_octet"]) is not int or not 1 <= data["network_third_octet"] <= 254
            or type(data["full_ci"]) is not int or data["full_ci"] <= 0
            or not re.fullmatch(r"[0-9a-f]{40}", data["source_sha"] or "")):
        raise ValueError("Immutable runtime/source/provider binding required")
    return data


def _controller_certificates():
    for directory in (CONTROL_PKI.parent, CONTROL_PKI):
        reader._trusted(directory, 0o700, directory=True)
    for name in ("client.pem", "client.key"):
        reader._trusted(CONTROL_PKI/name, 0o400)
    for directory in set((*reader.HELPER.parents, *CONTROL_PKI.parents)):
        info = directory.lstat()
        if directory.resolve() != directory or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("Untrusted controller identity ancestor")
    reader._trusted(reader.HELPER, 0o755)
    with reader.HELPER.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != reader.HELPER_SHA:
            raise ValueError("Signing helper checksum mismatch")


def x509_session(config, *, controller, binding=None, expected_ca_pin=None):
    """Reader sessions open only with the verified captured binding and pin."""
    if type(config) is not dict or os.geteuid() != 0:
        raise ValueError("Validated production host scope required")
    if controller:
        _controller_certificates()
        args = [str(reader.HELPER), "credential-process", "--certificate", str(CONTROL_PKI/"client.pem"),
            "--private-key", str(CONTROL_PKI/"client.key"), "--region", "us-east-1",
            "--trust-anchor-arn", config["controller_anchor_arn"],
            "--profile-arn", config["controller_profile_arn"],
            "--role-arn", config["controller_role_arn"], "--session-duration", "900"]
    else:
        checked = reader.validate_binding(binding) if binding is not None else reader.load_binding()
        # REC-2: no reader session opens without the A3-attested AWS CRL
        # readback bound to the local CRL in this same fence.
        reader.verify_local(checked, expected_ca_pin=expected_ca_pin,
                            require_crl_readback=True)
        args = reader.helper_args(checked)
    result = subprocess.run(args, env=reader.ENV, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20, check=True)
    return reader.parse_session(result.stdout, datetime.now(timezone.utc))


def service_client(credentials, service):
    if service not in SERVICES:
        raise ValueError("Unexpected scoped AWS service")
    from botocore.session import Session
    from botocore.config import Config
    # No ambient profile/config, latency SDK fallback or metadata credentials.
    return Session(session_vars={"config_file": (None, None, "/dev/null", None),
        "credentials_file": (None, None, "/dev/null", None),
        "profile": (None, None, None, None)}).create_client(service, region_name="us-east-1",
        endpoint_url=SERVICES[service], verify=reader.CA_BUNDLE,
        aws_access_key_id=credentials["AccessKeyId"], aws_secret_access_key=credentials["SecretAccessKey"],
        aws_session_token=credentials["SessionToken"], config=Config(connect_timeout=3, read_timeout=5,
            retries={"total_max_attempts": 1}, proxies={}, ignore_configured_endpoint_urls=True))


def _pinned_host_record(path, digest):
    """Accept only the reviewed root-owned file, not a search-path import."""
    raw = protected_file(path)
    if path.lstat().st_mode & 0o777 != 0o600 or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Installed admission evidence differs from reviewed pin: "+path.name)
    return raw


def _private_module(name, path, raw):
    # Execute already-verified bytes with a private module name; do not import
    # a generic preflight from sys.modules, sys.path or a stale bytecode cache.
    module = ModuleType(name)
    module.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), module.__dict__)
    return module


def docker_identity(run=subprocess.check_output):
    text = run(["/usr/bin/systemctl", "show", "docker.service", "-p", "MainPID",
                "-p", "InvocationID", "-p", "ActiveState"],
               stderr=subprocess.DEVNULL, timeout=15).decode()
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def commerce_identity(receipt, run=subprocess.check_output):
    """Verify the receipt containers and the read-only composite release mount.

    Beyond IDs/StartedAt, the WordPress container must mount the exact
    read-only bakata-core bind from the receipt's admitted release (a
    themes-only or otherwise unrelated bind under the same root no longer
    suffices). Receipts issued by the D1-efectiva preflight also bind the
    primary network ID and endpoint IPs; when present they are re-checked
    against the inspected containers.
    """
    commerce = receipt["commerce"]
    if (not isinstance(commerce, dict) or commerce.get("mode") != "composite"
            or not isinstance(commerce.get("release"), str)
            or not isinstance(commerce.get("wp"), dict) or not isinstance(commerce.get("db"), dict)):
        raise ValueError("Unexpected commercial identity")
    releases = Path("/srv/bakata/releases")
    release_root = Path(commerce["release_root"]) if commerce.get("release_root") else releases/commerce["release"]
    if release_root.parent != releases or release_root.name != commerce["release"]:
        raise ValueError("Commercial release changed")
    inspected, rows = {}, {}
    for role in ("wp", "db"):
        expected = commerce[role]
        value = json.loads(run(["/usr/bin/docker", "inspect", expected["id"]],
                               stderr=subprocess.DEVNULL, timeout=15))[0]
        if (value.get("Id") != expected["id"] or value["State"].get("Running") is not True
                or value["State"].get("StartedAt") != expected["started_at"]
                or value.get("Name") != expected["name"]):
            raise ValueError("Commercial container identity changed")
        inspected[role] = {"id": expected["id"], "name": expected["name"],
                           "started_at": expected["started_at"]}
        rows[role] = value
    wp = rows["wp"]
    code = [mount for mount in wp.get("Mounts") or []
            if str(mount.get("Destination", "")).startswith("/var/www/html/")]
    roots = set()
    if not code or any(mount.get("Type") != "bind" or mount.get("RW") is not False
                      for mount in code):
        raise ValueError("Commercial code mount changed")
    for mount in code:
        try:
            roots.add(Path(mount["Source"]).relative_to(releases).parts[0])
        except (ValueError, IndexError):
            raise ValueError("Commercial release outside custody") from None
    if roots != {commerce["release"]}:
        raise ValueError("Commercial release changed")
    core = [mount for mount in code
            if mount.get("Destination") == WORDPRESS_PLUGIN_MOUNT]
    if (len(core) != 1 or core[0].get("Source") != str(release_root/"wp-content/plugins/bakata-core")):
        raise ValueError("Commercial bakata-core mount changed")
    if commerce.get("network_id") is not None:
        endpoints_receipt = commerce.get("endpoints") or {}
        primary_name = next((name for name, ips in endpoints_receipt.items()
                             if isinstance(ips, dict) and "db" in ips), None)
        for role in ("wp", "db"):
            nets = (rows[role].get("NetworkSettings") or {}).get("Networks") or {}
            if primary_name is None or not isinstance(nets.get(primary_name), dict) \
                    or nets[primary_name].get("NetworkID") != commerce["network_id"]:
                raise ValueError("Commercial network identity changed")
            receipt_ip = (endpoints_receipt.get(primary_name) or {}).get(role)
            if receipt_ip is not None and nets[primary_name].get("IPAddress") != receipt_ip:
                raise ValueError("Commercial network identity changed")
    return {"mode": "composite", "release": commerce["release"], **inspected}


def no_pilot():
    for args in (("container", "ls", "-aq"), ("network", "ls", "-q")):
        value = subprocess.check_output(
            ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", *args,
             "--filter", "label=bakata.pilot.run"],
            stderr=subprocess.DEVNULL, timeout=15)
        if value.strip():
            raise ValueError("Pilot resources remain")


def verify_stock_stop():
    _pinned_host_record(STOCK_DROP, STOCK_DROP_SHA)
    _pinned_host_record(STOCK_STOP/"current.json", STOCK_STOP_SHA)
    boundary = load_intent(STOCK_STOP)
    if EmergencyStop(boundary).verify() is not True:
        raise ValueError("Corrective stock capture stop not verified")
    _pinned_host_record(STOCK_STOP/"current.json", STOCK_STOP_SHA)


def production_admission(*, require_empty=True, active_run=None):
    """Validate installed barriers and receipt-anchored commerce; never restart either."""
    receipt = verify_boot_receipt()
    # Re-anchor through the append-only observation chain; the B5 receipt
    # itself is never rewritten. Unaccredited drift still fails closed.
    docker, commerce = resolve_boot_identity(receipt)
    if docker_identity() != docker:
        raise ValueError("Docker identity changed")
    commerce_identity({**receipt, "commerce": commerce})
    if require_empty:
        no_pilot()
    EmergencyStop(load_intent(RESEARCH_STATE/"live-egress")).verify()
    EmergencyStop(load_intent(RESEARCH_STATE/"live-egress-pages-4-13")).verify()
    EmergencyStop(load_intent(RESEARCH_STATE/"live-egress-pages-5-13")).verify()
    historical_stops()
    verify_stock_stop()
    verify_boot_stop()
    recurring_stops(active_run=active_run)
    return True


class HostWindow:
    """Container lifecycle for a single durable claim; no implicit credentials."""
    def __init__(self, *, root, claim, config):
        self.claim, self.config = claim, config
        self.directory = Path(root)/claim["directory"]
        self.state = self.directory/"live"
        self.run, self.until = claim["plan"]["run"], claim["plan"]["until"]
        self.root = self.state/"runs"/self.run
        self.stack = ExitStack()
        self.closed = False
        self.child = self.binding = self.egress = self.docker = self.ledger = None
        third = config["network_third_octet"]
        self.boundary = EgressBinding("bk-e"+self.run[-8:], "ens5",
            f"10.252.{third}.0/24", f"10.252.{third}.2", config["provider_ipv4"], self.run)
        self.private = f"10.253.{third}.0/24"

    def close(self):
        if self.closed:
            return True
        errors = []
        state = self.state/"egress"
        if (state/"current.json").exists():
            try:
                EmergencyStop(load_intent(state)).close()
            except Exception:
                errors.append("stop")
        if self.child is not None and self.child.poll() is None:
            try:
                terminate_child(self.child)
            except Exception:
                errors.append("child")
        try:
            if self.binding is not None:
                runtime = DockerRuntime(self.binding)
                runtime.remove_fixed("proxy"); runtime.remove_workers()
                runtime.remove_fixed("database"); runtime.confirm_absent()
                self.docker.cleanup_stopped()
                cleanup_private_files(self.binding)
            elif (self.state/"shape-intent.json").exists():
                # A creation may fail after shape intent but before a full binding.
                from .research_live_guarded_recovery import load_shape
                plan, _ = load_shape(self.state)
                if plan.boundary != load_intent(self.state/"egress"):
                    raise ValueError("Unbound shape and emergency intent differ")
                ShapeDocker(plan).cleanup_stopped()
                cleanup_private_files(plan)
        except Exception:
            errors.append("resources")
        try:
            self.stack.close()
        except Exception:
            errors.append("pki")
        if (state/"current.json").exists():
            try:
                boundary = load_intent(state)
                deny = DenyAdapter(boundary)
                observed = {f:{c:deny._rules(f,c) for c in chains} for f,chains in boundary.rules().items()}
                try:
                    boundary.verify_prefixes(observed, allow_provider=True)
                except ValueError:
                    deny.verify()
                else:
                    restore(boundary.transition_payload(observed, allow_provider=False))
                    deny.verify()
                lease = KernelLease(boundary)
                command(["-f", "-"], lease.revoke_payload())
                inspect_lease(lease, command(["-j", "list", "table", "inet", lease.table]), active=False)
                EmergencyStop(boundary).verify()
            except Exception:
                errors.append("egress")
        if errors:
            raise ValueError("Uncertain scoped cleanup: "+",".join(errors))
        production_admission()
        self.closed = True
        return True


class LiveCensusRuntime:
    def __init__(self, *, config_path=CONFIG, publisher=PUBLISHER):
        self.config_path, self.publisher = Path(config_path), Path(publisher)

    def execute(self, *, root, claim, archive, policy_path):
        # Fail fast on the reader binding before any provisioning: the
        # session may only open with this verified identity/pin, captured
        # here and re-checked by the window and the capture worker.
        binding = reader.validate_binding(reader.load_binding())
        # REC-2: receipt + CRL/pin/serial fence before any provisioning,
        # reservation downstream, or session opening.
        local = reader.verify_local(binding, expected_ca_pin=binding["ca_sha256"],
                                    require_crl_readback=True)
        binding_sha = reader.binding_digest(binding)
        # The configured Dropi secret must belong to the same provider store
        # as the reserved claim: provenance and credential are separate
        # commitments and one never stands in for the other.
        if SECRET.store != claim["plan"]["store"]:
            raise ValueError("Credential store differs from the reserved claim")
        window = HostWindow(root=root, claim=claim, config=controller_config(self.config_path))
        try:
            prepare_window(window)
            controller = x509_session(window.config, controller=True)
            with ExitStack() as stack:
                sts = stack.enter_context(closing(service_client(controller, "sts")))
                roles = stack.enter_context(closing(service_client(controller, "rolesanywhere")))
                scheduler = stack.enter_context(closing(service_client(controller, "scheduler")))
                with _reader_window(policy_path=policy_path, sts=sts, roles=roles,
                                    scheduler=scheduler, close_egress=window.close,
                                    reserved_until=window.until,
                                    expected_policy_digest=claim["policy_digest"],
                                    binding=binding,
                                    expected_ca_pin=binding["ca_sha256"]) as (admit, receipt):
                    if (receipt.get("reader_binding_sha256") not in (None, binding_sha)
                            or receipt.get("reader_ca_sha256") not in (None, binding["ca_sha256"])):
                        raise ValueError("Reader window binding differs from captured binding")
                    admit()
                    window.egress.grant(verify_runtime=window.verify_runtime)
                    durable(window.directory/"window-admission.json", encode({
                        "schema": ADMISSION_SCHEMA,
                        "policy_digest": receipt["policy_digest"],
                        "watchdog_run": receipt["run"], "watchdog_at": receipt["watchdog_at"],
                        "deadline": receipt["deadline"], "plan": claim["plan"],
                        "credential_ref": binding_ref(SECRET),
                        "credential_store": SECRET.store,
                        "reader_binding_sha256": binding_sha,
                        "reader_generation": binding["generation"],
                        "reader_ca_sha256": binding["ca_sha256"],
                        "reader_anchor_arn": binding["anchor_arn"],
                        "reader_profile_arn": binding["profile_arn"],
                        "reader_leaf_serial": local.get("leaf_serial") if isinstance(local, dict) else None}).encode())
                    source = "from intelligence.catalog_census_runtime import capture_worker; capture_worker()"
                    window.child = subprocess.Popen([sys.executable, "-c", source,
                            str(window.directory), str(archive), str(policy_path), str(self.config_path)],
                        env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin", "HOME":"/nonexistent", "LC_ALL":"C",
                             "PYTHONDONTWRITEBYTECODE":"1", "PYTHONPATH":os.environ["PYTHONPATH"],
                             "AWS_EC2_METADATA_DISABLED":"true", "AWS_CONFIG_FILE":"/dev/null",
                             "AWS_SHARED_CREDENTIALS_FILE":"/dev/null"},
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        start_new_session=True)
                    supervise(DockerRuntime(window.binding), window.child, window.binding.until, egress=window.egress)
            if receipt["state"] != "reader-disabled-verified":
                raise ValueError("Reader closure not verified")
            with closing(PilotLedger(window.root/"ledger.sqlite")) as ledger:
                materialize_window(window.directory, ledger)
            durable(window.directory/"runtime-receipt.json", encode({
                "pilot_ledger": str(window.root/"ledger.sqlite"),
                "reader_state": "reader-disabled-verified", "egress_closed": True}).encode())
        finally:
            window.close()

    def _frames(self, directory, hashes):
        paths = sorted(Path(directory).glob("page-*.json"))
        if [hashlib.sha256(p.read_bytes()).hexdigest() for p in paths] != hashes:
            raise ValueError("Page digest changed before publication")
        result = []
        for path in paths:
            at, page = decode(path.read_bytes(), datetime.now(timezone.utc))
            rows = []
            for row in page["rows"]:
                def amount(value):
                    if value is None: return ""
                    value = Decimal(value)
                    if value != value.to_integral_value(): raise ValueError("Never round provider prices")
                    return str(int(value))
                rows.append({"external_id":row["external_id"], "sku":row["sku"], "title":row["title"],
                    "display_price":amount(row["base_price"]), "suggested_price":amount(row["suggested_price"]),
                    "display_stock":"" if row["simple_stock"] is None else str(row["simple_stock"]),
                    "category":", ".join(row["categories"]), "warehouse":row["warehouse"],
                    "store":"bakata.store", "supplier_store_id":page["store_id"]})
            if rows:
                result.append({"schema":"bakata-dropify-visible-v2", "captured_at":datetime.fromisoformat(at).isoformat(timespec="milliseconds").replace("+00:00", "Z"), "rows":rows})
        return result

    def _publisher_source(self):
        if not self.publisher.is_absolute() or not self.publisher.is_file():
            raise ValueError("Publisher must not be replaceable")
        info = self.publisher.lstat()
        if (self.publisher.resolve() != self.publisher or not self.publisher.is_file()
                or info.st_uid != 0 or info.st_mode & 0o022):
            raise ValueError("Publisher must not be replaceable")
        # Pass reviewed host source to PHP CLI; payload remains on stdin.
        source = read_record(self.publisher, 32768).decode("utf-8")
        if not source.startswith("<?php\n"):
            raise ValueError("Unexpected publisher source")
        return source.removeprefix("<?php\n")

    def _invoke_publisher(self, mode, payload):
        container = wordpress_container(expected_id=_receipt_wp_id())
        result = subprocess.run(["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "exec", "--user", "33:33", "-i", container,
            "php", "-d", "display_errors=0", "-d", "log_errors=0", "-d", "zend.exception_ignore_args=1",
            "-r", self._publisher_source(), "--", mode],
            input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
        if result.returncode or len(result.stdout) > 65536:
            raise ValueError("Publication uncertain; inspect read-only, do not replay write")
        try:
            response = json.loads(result.stdout)
        except (TypeError, ValueError):
            raise ValueError("Publication response invalid; inspect read-only") from None
        if not isinstance(response, dict):
            raise ValueError("Publication response invalid; inspect read-only")
        return response

    def _publish(self, directory, hashes, mode):
        self._publisher_source()
        frames = self._frames(directory, hashes)
        if not frames:
            return {"state":"intelligence-verified","page_hashes":hashes,"products":0}
        nonempty_hashes = [digest for digest, path in zip(hashes, sorted(Path(directory).glob("page-*.json")))
                           if decode(path.read_bytes(), datetime.now(timezone.utc))[1]["rows"]]
        response = self._invoke_publisher(mode, json.dumps(
            {"pages":frames, "pageHashes":nonempty_hashes}).encode())
        return {"state":response.get("state"), "page_hashes":hashes,
                "products":response.get("products")}

    def publish(self, directory, hashes):
        return self._publish(directory, hashes, "publish")

    def verify_publication(self, directory, hashes):
        return self._publish(directory, hashes, "verify")

    def publish_status(self, status):
        """Record read-only coordinator telemetry; never touches commerce."""
        response = self._invoke_publisher("status", encode(status).encode())
        if (response.get("state") != "status-recorded"
                or response.get("published_at") != status.get("published_at")):
            raise ValueError("Status publication readback required")
        return response


def prepare_window(window):
    """Existing provisioning/guard functions, never to recurrent fixtures."""
    # REC-2: provisioning never starts without the verified reader
    # binding, pin/serial fence and the A3-attested AWS CRL readback.
    _binding = reader.validate_binding(reader.load_binding())
    reader.verify_local(_binding, expected_ca_pin=_binding["ca_sha256"],
                        require_crl_readback=True)
    from research_live_pki import packages
    from research_live_guarded_service import verify_host
    production_admission()
    require_capacity(COMPACT_LAB)
    # Predecessorless page 1: re-verify before any effect (directory,
    # egress preparation or PKI materialization). Two disjoint claims:
    # PRISTINE first window (empty bridge) or a sweep start (page 1 of a
    # new sweep bound to the frozen previous snapshot, P2).
    if window.claim.get("predecessor_ledger") is None:
        if isinstance(window.claim.get("sweep_start"), dict):
            verify_sweep_claim(window.directory.parent, window.claim,
                               now=int(time.time()))
        else:
            verify_pristine_claim(window.claim)
    window.directory.mkdir(mode=0o700)
    durable(window.directory/"run.json", encode(window.claim["plan"]).encode())
    for path in (window.state, window.state/"runs", window.root):
        path.mkdir(mode=0o700)
    if not verify_host(window.boundary, window.private):
        raise ValueError("Dedicated subnets collide with host routes")
    (window.state/"egress").mkdir(mode=0o700)
    window.egress = EgressLifecycle(window.state, window.root,
                                    window.boundary, until=window.until,
                                    intent_state=window.state/"egress")
    window.egress.prepare()
    pki = window.stack.enter_context(packages(window.root, window.run, window.until))
    if window.claim.get("predecessor_ledger") is None:
        ledger = PilotLedger.initialize(window.root/"ledger.sqlite", window.claim["plan"],
                                        now=int(time.time()), predecessor=None)
    else:
        with closing(PilotLedger(Path(window.claim["predecessor_ledger"]).resolve())) as predecessor:
            ledger = PilotLedger.initialize(window.root/"ledger.sqlite", window.claim["plan"],
                                            now=int(time.time()), predecessor=predecessor)
    window.stack.callback(ledger.close)
    os.chown(ledger.path, 0, 33)
    ledger.path.chmod(0o640)
    with os.fdopen(os.open(window.root/"db-password",
            os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW, 0o400), "wb") as handle:
        handle.write(secrets.token_hex(32).encode()); handle.flush(); os.fsync(handle.fileno())
    os.chown(window.root/"db-password", 33, 33)
    (window.root/"proxy-gate").mkdir(mode=0o755)
    (window.root/"proxy-gate").chmod(0o755)  # systemd UMask=0077
    third = window.config["network_third_octet"]
    shape = ShapePlan(window.boundary, window.private, f"10.253.{third}.3", f"10.253.{third}.2",
        window.until, window.config["images"]["worker"], window.config["images"]["database"],
        window.config["images"]["proxy"], window.root, pki/"client", guarded_proxy=True)
    docker, deny = ShapeDocker(shape), DenyAdapter(window.boundary)
    window.docker = docker
    binding = stage_shape(window.state, shape, docker, deny, deny_prepared=True,
                          verify_host=lambda:verify_host(window.boundary, window.private))
    window.binding = binding
    boot_shape(window.state, binding, docker, deny)
    boot_guarded_proxy(window.state, binding, docker, deny, ledger)
    def verify():
        production_admission(require_empty=False, active_run=window.run)
        preflight(binding, profile=COMPACT_LAB)
        pp, dp = (docker.inspect("container", binding.proxy)["State"]["Pid"],
                  docker.inspect("container", binding.database)["State"]["Pid"])
        with ExitStack() as stack:
            pg, dg = ProxyDnsGuard(pp, shape), PrivateDnsGuard(dp, shape)
            stack.callback(pg.close); stack.callback(dg.close)
            pg.verify(); dg.verify()
            if pg.listeners() != [shape.proxy_private+":8443"]:
                raise ValueError("Proxy listener drift")
        return True
    window.verify_runtime = verify


def _close_active(root, config_path):
    root = Path(root)
    with coordinator_ledger(root) as receipts:
        state = receipts._read(KEY)
    active = state["active"]
    if active is None:
        return {"state": "no-active-window", "provider_calls_this_action": 0}
    plan = active.get("plan") or {}
    first, last = plan.get("first"), plan.get("last")
    # First-window membership is one exception to the generic range:
    # checkpoint still at windows==0, runtime kind, no predecessor, the
    # window-0001 directory and a bounded initial last. No range extension.
    initial_membership = (
        state.get("windows") == 0 and first == 1
        and active.get("predecessor_ledger") is None
        and active.get("directory") == "window-0001"
        and type(last) is int and 1 <= last <= 10)
    # Sweep-start membership (P2): page 1 of a new sweep, predecessorless,
    # next window directory, sweep_start bound to a frozen previous
    # snapshot recorded in checkpoint state. A bare page-1 claim without
    # that binding is still unknown and never closed here.
    marker = active.get("sweep_start") if isinstance(active.get("sweep_start"), dict) else {}
    frozen = [item for item in (state.get("snapshots") or [])
              if isinstance(item, dict) and item.get("sweep") == marker.get("previous_sweep")]
    sweep_membership = (
        first == 1 and active.get("predecessor_ledger") is None
        and "initial" not in active
        and marker.get("schema") == SWEEP_START_SCHEMA
        and type(marker.get("sweep")) is int
        and type(marker.get("previous_sweep")) is int
        and marker.get("sweep") == marker.get("previous_sweep") + 1
        and len(frozen) == 1
        and active.get("directory") == f"window-{state.get('windows', -1) + 1:04d}"
        and type(last) is int and 1 <= last <= 10)
    if active.get("kind") != "runtime" or not (
            initial_membership or sweep_membership
            or (type(first) is int and type(last) is int and 4 <= first <= last)):
        raise ValueError("Unknown active claim; do not recreate or skip")
    window = HostWindow(root=root, claim=active, config=controller_config(config_path))
    try:
        window.binding = load_binding(window.state) if window.state.is_dir() else None
        if window.binding is not None:
            from .research_live_guarded_recovery import load_shape
            plan, _ = load_shape(window.state)
            window.docker = ShapeDocker(plan)
        window.close()
        return {"state": "active-window-closed-claim-retained", "provider_calls_this_action": 0,
                "run": active["plan"]["run"], "egress_guard_retained": True}
    finally:
        window.stack.close()


def capture_worker():
    """Run only from the persisted authorized live binding, in a separate session."""
    directory, archive = Path(sys.argv[1]), Path(sys.argv[2])
    policy_path, config_path = Path(sys.argv[3]), Path(sys.argv[4])
    state = directory/"live"
    binding = load_binding(state)
    if binding is None:
        raise ValueError("No authoritative committed runtime binding; never retry")
    config = controller_config(config_path)
    admission = json.loads(read_record(directory/"window-admission.json", 16384))
    with closing(PilotLedger(binding.root/"ledger.sqlite")) as ledger:
        plan = json.loads(read_record(directory/"run.json", 8192))
        if (set(admission) != {"schema", "policy_digest", "watchdog_run", "watchdog_at", "deadline", "plan",
                               "credential_ref", "credential_store",
                               "reader_binding_sha256", "reader_generation", "reader_ca_sha256",
                               "reader_anchor_arn", "reader_profile_arn", "reader_leaf_serial"}
                or admission["schema"] != ADMISSION_SCHEMA
                or admission["plan"] != plan or plan != _plan_from_ledger(ledger)
                or admission["deadline"] != plan["until"]
                or admission["credential_store"] != plan["store"]):
            raise ValueError("Worker admission differs from reserved ledger")
    # Same captured reader binding as the parent window: digest, pin,
    # generation/serial must match the admission before any session opens.
    reader_binding = reader.validate_binding(reader.load_binding())
    if (reader.binding_digest(reader_binding) != admission["reader_binding_sha256"]
            or reader_binding["ca_sha256"] != admission["reader_ca_sha256"]
            or reader_binding["generation"] != admission["reader_generation"]
            or reader_binding["anchor_arn"] != admission["reader_anchor_arn"]
            or reader_binding["profile_arn"] != admission["reader_profile_arn"]):
        raise ValueError("Reader binding differs from window admission")
    local = reader.verify_local(reader_binding,
                                expected_ca_pin=admission["reader_ca_sha256"],
                                require_crl_readback=True)
    if local.get("leaf_serial") != admission["reader_leaf_serial"]:
        raise ValueError("Reader leaf differs from window admission")
    credentials = x509_session(config, controller=True)
    with closing(service_client(credentials, "sts")) as sts, \
         closing(service_client(credentials, "rolesanywhere")) as roles, \
         closing(service_client(credentials, "scheduler")) as scheduler:
        control_identity(sts)
        reader_credentials = x509_session(config, controller=False, binding=reader_binding,
                                          expected_ca_pin=admission["reader_ca_sha256"])
        with closing(service_client(reader_credentials, "sts")) as reader_sts:
            reader.validate_identity(reader_sts.get_caller_identity())
        with closing(service_client(reader_credentials, "secretsmanager")) as secret, \
             closing(sqlite3.connect(archive)) as db, \
             closing(PilotLedger(binding.root/"ledger.sqlite")) as ledger:
            db.execute("PRAGMA synchronous=FULL")
            bridge = BridgeArchive(db)
            launch = delivery(ledger, SECRET, secret,
                DockerPageLauncher(ledger, binding, profile=COMPACT_LAB),
                admission=admission)
            count = 0
            while ledger.status()["state"] == "ready":
                wait = max(0, ledger.status()["not_before"]-int(time.time()))
                if wait:
                    time.sleep(wait)
                # Per-page local re-verification: retire/divergence blocks
                # the next page; the parent finally still disables the
                # captured targets.
                current_local = reader.verify_local(
                    reader_binding, expected_ca_pin=admission["reader_ca_sha256"],
                    require_crl_readback=True)
                if current_local.get("leaf_serial") != admission["reader_leaf_serial"]:
                    raise ValueError("Reader leaf changed during page sequence")
                verify_active_window(policy_path=policy_path,
                    expected_policy_digest=admission["policy_digest"], roles=roles,
                    scheduler=scheduler, watchdog_run=admission["watchdog_run"],
                    watchdog_at=admission["watchdog_at"], now=datetime.now(timezone.utc),
                    binding=reader_binding,
                    expected_ca_pin=admission["reader_ca_sha256"],
                    expected_binding_digest=admission["reader_binding_sha256"])
                scope = ledger.start_page(now=int(time.time()))
                remaining = scope["until"]-time.time()
                if remaining <= 0:
                    raise ValueError("Reserved page expired")
                raw = launch(scope, timeout=min(35, remaining))
                ledger.save(scope, raw, now=int(time.time()))
                ledger.archive_saved(bridge, now=int(time.time()))
                count += 1
                if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Archive integrity failure")
            if count == 0:
                raise ValueError("No complete reserved page; never retry")


def valid_admin_request(request, approved, now):
    """WP is a request signal, never the policy authority."""
    if (not isinstance(request, dict) or set(request) !=
            {"schema", "request_id", "operator_id", "requested_at", "expires_at"}
            or request["schema"] != "bakata-catalog-census-request-v1"
            or not isinstance(request["request_id"], str)
            or not re.fullmatch(r"catalog-[a-f0-9]{32}", request["request_id"])
            or any(type(request[k]) is not int for k in ("operator_id","requested_at","expires_at"))
            or request["operator_id"] <= 0
            or not request["requested_at"] <= now < request["expires_at"]
            or request["expires_at"]-request["requested_at"] != 604800):
        return False
    return (approved.get("approval_ref") == request["request_id"]
            and type(approved.get("valid_until")) is int
            and now < approved["valid_until"] <= request["expires_at"])


def _receipt_wp_id():
    """WordPress container ID bound in the verified boot receipt.

    Re-verified at the point of use (before any ``docker exec``): the boot
    receipt must verify, and its commerce release must be the release of
    the admitted composite manifest.
    """
    receipt = verify_boot_receipt()
    commerce = receipt.get("commerce") if isinstance(receipt, dict) else None
    wp = commerce.get("wp") if isinstance(commerce, dict) else None
    ident = wp.get("id") if isinstance(wp, dict) else None
    if not isinstance(ident, str) or not ident or not isinstance(commerce, dict) \
            or not isinstance(commerce.get("release"), str):
        raise ValueError("Boot receipt does not bind a WordPress container")
    from .reader_admission import read as read_admission
    admitted = Path(read_admission()["composite_runtime"]["manifest"]).parent
    releases = Path("/srv/bakata/releases")
    release_root = Path(commerce["release_root"]) if commerce.get("release_root") \
        else releases/commerce["release"]
    if release_root != admitted:
        raise ValueError("Boot receipt release differs from admitted manifest release")
    return ident


def wordpress_container(expected_id=None):
    """Resolve WordPress by mount, bound to the admitted composite runtime.

    Callers that exec into the container must pass ``expected_id`` from the
    verified boot receipt (see ``_receipt_wp_id``) so the container that
    receives ``docker exec`` is exactly the admitted one.
    """
    from .reader_admission import read as read_admission
    release = Path(read_admission()["composite_runtime"]["manifest"]).parent
    docker = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
    listing = subprocess.run([*docker, "ps", "--quiet", "--no-trunc", "--filter", "status=running"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, check=True)
    identifiers = [line for line in listing.stdout.decode().splitlines() if line]
    if not identifiers or len(set(identifiers)) != len(identifiers):
        raise ValueError("Ambiguous running container inventory")
    mounts = {}
    for ident in identifiers:
        result = subprocess.run([*docker, "inspect", "--format", "{{json .Mounts}}", ident],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=15, check=True)
        value = json.loads(result.stdout)
        if not isinstance(value, list):
            raise ValueError("Invalid mount inventory")
        mounts[ident] = value
    return select_wordpress_container(mounts, release, expected_id=expected_id)


def require_admin_request(approved, now):
    """WP request/pause gate for BOTH initial and maintenance modes (REC-1).

    Chosen semantics (P2): there is no mode bypass. Every tick, including
    maintenance sweeps, requires a current WP census request bound to this
    policy (approval_ref == request_id, valid_until within the request
    window); a WP pause/cancel makes censusRequest() return null and thus
    fails closed here. v1 policies without a mode are gated the same way.
    The host policy remains the authority for amounts; WP is only the
    request/pause signal, read through the fixed local CLI below.
    """
    # Fixed local application CLI, read only. No command, path, limit, actor or
    # provider endpoint supplied by WP. No credentials cross this boundary.
    php = r"""define('WP_USE_THEMES',false);define('DOING_CRON',true);
$_SERVER['HTTP_HOST']='bakata.store';$_SERVER['HTTPS']='on';$_SERVER['REQUEST_METHOD']='GET';
require '/var/www/html/wp-load.php';wp_set_current_user(1);
echo json_encode(\Bakata\Core\Intelligence\VisibleCatalogPanel::censusRequest(time()),JSON_THROW_ON_ERROR);"""
    try:
        container = wordpress_container(expected_id=_receipt_wp_id())
        result = subprocess.run(["/usr/bin/docker","--host","unix:///var/run/docker.sock",
            "exec","--user","33:33","-i",container,"php",
            "-d","display_errors=0","-d","log_errors=0","-r",php],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=10, check=True)
        if len(result.stdout)>4096:
            return False
        return valid_admin_request(json.loads(result.stdout),approved,now)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return False


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--policy", type=Path, default=POLICY)
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--publisher", type=Path, default=PUBLISHER)
    parser.add_argument("--status", action="store_true", help="Read-only checkpoint/closure; never provisions or activates")
    parser.add_argument("--close-active", action="store_true", help="Close existing active window only; never execute its pages")
    parser.add_argument("--abandon-active", action="store_true", help="Abort a claim that failed before any provider request; budget stays charged")
    parser.add_argument("--clear-retry-hold", metavar="APPROVAL_REF", help="Clear the retry hold with an explicit operator authorization reference")
    parser.add_argument("--repair-abandoned-window", type=int, metavar="NUMBER", help="Rebind a pre-fix abandoned window receipt")
    parser.add_argument("--approval-ref", metavar="REF", help="Explicit authorization reference for a repair")
    parser.add_argument("--reconcile-active", action="store_true", help="Read-only reconciliation of verified closure and publication")
    parser.add_argument("--seed-ledger", type=Path)
    parser.add_argument("--seed-windows", nargs="+", type=Path)
    parser.add_argument("--publish-status", action="store_true",
                        help="Record read-only coordinator telemetry in Intelligence")
    args = parser.parse_args()
    import fcntl
    if args.status:
        from .catalog_census_coordinator import status
        with (args.root/"autocensus.lock").open("r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_SH)
            result = status(args.root, now=int(time.time()))
    elif args.close_active:
        from .research_local_autocensus import _lock
        with _lock(args.root):
            result = _close_active(args.root, args.config)
    elif args.abandon_active:
        from .catalog_census_coordinator import abandon_active
        result = abandon_active(args.root, now=int(time.time()))
    elif args.clear_retry_hold:
        from .catalog_census_coordinator import clear_retry_hold
        result = clear_retry_hold(args.root, now=int(time.time()),
                                  approval_ref=args.clear_retry_hold)
    elif args.repair_abandoned_window is not None:
        from .catalog_census_coordinator import repair_abandoned_window
        if not args.approval_ref:
            parser.error("--approval-ref required with --repair-abandoned-window")
        result = repair_abandoned_window(args.root, number=args.repair_abandoned_window,
                                         now=int(time.time()), approval_ref=args.approval_ref)
    elif args.seed_windows or args.seed_ledger:
        if not args.seed_windows or not args.seed_ledger:
            parser.error("Explicit ordered seed windows AND final ledger required")
        result = adopt_windows(args.root, args.seed_windows, args.seed_ledger, now=int(time.time()))
    elif args.publish_status:
        from .catalog_census_coordinator import snapshot
        adapter = LiveCensusRuntime(config_path=args.config, publisher=args.publisher)
        result = adapter.publish_status(snapshot(args.root, now=int(time.time())))
    else:
        adapter = LiveCensusRuntime(config_path=args.config, publisher=args.publisher)
        now = int(time.time())
        if args.reconcile_active:
            result = reconcile_active(args.root, adapter=adapter, now=now)
        else:
            result = tick(args.root, policy_path=args.policy, now=now, adapter=adapter, clock=time.time,
                          request_check=require_admin_request)
        # Telemetry is best effort and never turns a completed capture into a failure.
        try:
            from .catalog_census_coordinator import snapshot
            result["status_publication"] = adapter.publish_status(snapshot(args.root, now=int(time.time())))
        except Exception as error:
            result["status_publication"] = {"state": "not-published", "error": type(error).__name__}
    print(encode(result))


if __name__ == "__main__":
    main()

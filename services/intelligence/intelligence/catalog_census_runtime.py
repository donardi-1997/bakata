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

from .catalog_census_coordinator import (
    ROOT, POLICY, KEY, adopt_windows, ledger as coordinator_ledger,
    materialize_window, reconcile_active, tick, _plan_from_ledger,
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
from .research_live_credential_delivery import delivery
from . import research_reader_identity as reader
from .research_reader_window import _reader_window, control_identity, verify_active_window
from .storage import encode

CONFIG = Path("/etc/bakata/research/catalog-census-controller.json")
PUBLISHER = Path("/opt/bakata/research/infra/research-worker/catalog-census-publication.php")
CONTROL_PKI = Path("/etc/bakata/research/catalog-controller-identity/client")
INSTALL_ROOT = Path("/var/lib/bakata-research/boot-install-b8324bc3")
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


def x509_session(config, *, controller):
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
        reader.verify_local()
        args = reader.helper_args()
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


def production_admission():
    """Validate installed barriers and unchanged commerce; never restart either."""
    if INSTALL_ROOT not in [Path(p) for p in sys.path]:
        sys.path.insert(0, str(INSTALL_ROOT))
    import preflight as installed
    import install_authorized as transaction
    receipt = json.loads((INSTALL_ROOT/"accepted.json").read_text())
    journal = json.loads((INSTALL_ROOT/"transaction.json").read_text())
    if (receipt["state"] != "PRODUCTION_PERMANENT_GUARDS_INSTALL_PASS"
            or transaction.inventory() != journal["candidate"]
            or installed.daemon() != receipt["docker"] or installed.commerce() != receipt["commerce"]):
        raise ValueError("Installed guards or commercial health changed")
    installed.no_pilot()
    EmergencyStop(load_intent(INSTALL_ROOT.parent/"live-egress")).verify()
    EmergencyStop(load_intent(INSTALL_ROOT.parent/"live-egress-pages-4-13")).verify()
    historical_stops()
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
        self.closed = True
        production_admission()
        return True


class LiveCensusRuntime:
    def __init__(self, *, config_path=CONFIG, publisher=PUBLISHER):
        self.config_path, self.publisher = Path(config_path), Path(publisher)

    def execute(self, *, root, claim, archive, policy_path):
        window = HostWindow(root=root, claim=claim, config=controller_config(self.config_path))
        try:
            prepare_window(window)
            controller = x509_session(window.config, controller=True)
            with ExitStack() as stack:
                sts = stack.enter_context(closing(service_client(controller, "sts")))
                roles = stack.enter_context(closing(service_client(controller, "rolesanywhere")))
                scheduler = stack.enter_context(closing(service_client(controller, "scheduler")))
                with _reader_window(policy_path=policy_path, sts=sts, roles=roles,
                                    scheduler=scheduler, close_egress=window.close) as (admit, receipt):
                    admit()
                    durable(window.directory/"window-admission.json", encode({
                        "schema": "bakata-census-window-admission-v1",
                        "policy_digest": receipt["policy_digest"],
                        "watchdog_run": receipt["run"], "watchdog_at": receipt["watchdog_at"],
                        "deadline": receipt["deadline"], "plan": claim["plan"]}).encode())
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
            durable(window.directory/"runtime-receipt.json", encode({
                "pilot_ledger": str(window.root/"ledger.sqlite"),
                "reader_state": "reader-disabled-verified", "egress_closed": True}).encode())
            with closing(PilotLedger(window.root/"ledger.sqlite")) as ledger:
                materialize_window(window.directory, ledger)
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
                    "category":", ".join(row["categories"]), "warehouse":row["warehouse"], "store":"bakata.store"})
            if rows:
                result.append({"schema":"bakata-dropify-visible-v1", "captured_at":at.replace("Z", ".000Z"), "rows":rows})
        return result

    def _publish(self, directory, hashes, mode):
        info = self.publisher.lstat()
        if self.publisher.resolve() != self.publisher or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("Publisher must not be replaceable")
        result = subprocess.run(["/usr/bin/docker", "exec", "--user", "33:33", "-i", "bakata-wordpress-1",
            "php", "-d", "display_errors=0", "-d", "log_errors=0", "-d", "zend.exception_ignore_args=1",
            str(self.publisher), mode], input=json.dumps({"pages":self._frames(directory, hashes),
            "pageHashes":hashes}).encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
        if result.returncode or len(result.stdout) > 65536:
            raise ValueError("Publication uncertain; inspect read-only, do not replay write")
        response = json.loads(result.stdout)
        return {"state":response["state"], "page_hashes":hashes, "products":response["products"]}

    def publish(self, directory, hashes):
        return self._publish(directory, hashes, "publish")

    def verify_publication(self, directory, hashes):
        return self._publish(directory, hashes, "verify")


def prepare_window(window):
    """Existing provisioning/guard functions, never to recurrent fixtures."""
    from research_live_pki import packages
    from research_live_guarded_service import verify_host
    production_admission()
    require_capacity(COMPACT_LAB)
    window.directory.mkdir(mode=0o700)
    window.root.mkdir(mode=0o700, parents=True)
    if not verify_host(window.boundary, window.private):
        raise ValueError("Dedicated subnets collide with host routes")
    (window.state/"egress").mkdir(mode=0o700)
    window.egress = EgressLifecycle(window.state/"egress", window.root,
                                    window.boundary, until=window.until)
    window.egress.prepare()
    pki = window.stack.enter_context(packages(window.root, window.run, window.until))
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
    third = window.config["network_third_octet"]
    shape = ShapePlan(window.boundary, window.private, f"10.253.{third}.3", f"10.253.{third}.2",
        window.until, window.config["images"]["worker"], window.config["images"]["database"],
        window.config["images"]["proxy"], window.root, pki/"client", guarded_proxy=True)
    docker, deny = ShapeDocker(shape), DenyAdapter(window.boundary)
    binding = stage_shape(window.state, shape, docker, deny,
                          verify_host=lambda:verify_host(window.boundary, window.private))
    boot_shape(window.state, binding, docker, deny)
    boot_guarded_proxy(window.state, binding, docker, deny, ledger)
    def verify():
        production_admission()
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
    window.egress.grant(verify_runtime=verify)
    window.binding, window.docker = binding, docker


def _close_active(root, config_path):
    root = Path(root)
    with coordinator_ledger(root) as receipts:
        state = receipts._read(KEY)
    active = state["active"]
    if active is None:
        return {"state": "no-active-window", "provider_calls_this_action": 0}
    if active.get("kind") != "runtime" or not 4 <= active["plan"]["first"] <= active["plan"]["last"]:
        raise ValueError("Unknown active claim; do not recreate or skip")
    window = HostWindow(root=root, claim=active, config=controller_config(config_path))
    try:
        window.binding = load_binding(window.state)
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
        if (set(admission) != {"schema", "policy_digest", "watchdog_run", "watchdog_at", "deadline", "plan"}
                or admission["schema"] != "bakata-census-window-admission-v1"
                or admission["plan"] != plan or plan != _plan_from_ledger(ledger)
                or admission["deadline"] != plan["until"]):
            raise ValueError("Worker admission differs from reserved ledger")
    credentials = x509_session(config, controller=True)
    with closing(service_client(credentials, "sts")) as sts, \
         closing(service_client(credentials, "rolesanywhere")) as roles, \
         closing(service_client(credentials, "scheduler")) as scheduler:
        control_identity(sts)
        reader_credentials = x509_session(config, controller=False)
        with closing(service_client(reader_credentials, "sts")) as reader_sts:
            reader.validate_identity(reader_sts.get_caller_identity())
        with closing(service_client(reader_credentials, "secretsmanager")) as secret, \
             closing(sqlite3.connect(archive)) as db, \
             closing(PilotLedger(binding.root/"ledger.sqlite")) as ledger:
            db.execute("PRAGMA synchronous=FULL")
            bridge = BridgeArchive(db)
            launch = delivery(ledger, SECRET, secret,
                DockerPageLauncher(ledger, binding, profile=COMPACT_LAB))
            count = 0
            while ledger.status()["state"] == "ready":
                wait = max(0, ledger.status()["not_before"]-int(time.time()))
                if wait:
                    time.sleep(wait)
                verify_active_window(policy_path=policy_path,
                    expected_policy_digest=admission["policy_digest"], roles=roles,
                    scheduler=scheduler, watchdog_run=admission["watchdog_run"],
                    watchdog_at=admission["watchdog_at"], now=datetime.now(timezone.utc))
                scope = ledger.start_page(now=int(time.time()))
                raw = launch(scope, timeout=min(35, scope["until"]-time.time()))
                durable(directory/("page-"+str(scope["page"])+".json"), raw)
                ledger.save(scope, raw, now=int(time.time()))
                ledger.archive_saved(bridge, now=int(time.time()))
                count += 1
                if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Archive integrity failure")
            if count == 0:
                raise ValueError("No complete reserved page; never retry")
            materialize_window(directory, ledger)


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--policy", type=Path, default=POLICY)
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--publisher", type=Path, default=PUBLISHER)
    parser.add_argument("--status", action="store_true", help="Read-only checkpoint/closure; never provisions or activates")
    parser.add_argument("--close-active", action="store_true", help="Close existing active window only; never execute its pages")
    parser.add_argument("--seed-ledger", type=Path)
    parser.add_argument("--seed-windows", nargs="+", type=Path)
    args = parser.parse_args()
    import fcntl
    if args.status:
        from .catalog_census_coordinator import status
        with (args.root/"autocensus.lock").open("r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_SH)
            result = status(args.root, now=int(time.time()))
    else:
        from .research_local_autocensus import _lock
        with _lock(args.root):
            if args.close_active:
                result = _close_active(args.root, args.config)
            elif args.seed_windows or args.seed_ledger:
                if not args.seed_windows or not args.seed_ledger:
                    parser.error("Explicit ordered seed windows AND final ledger required")
                result = adopt_windows(args.root, args.seed_windows, args.seed_ledger, now=int(time.time()))
            else:
                adapter = LiveCensusRuntime(config_path=args.config, publisher=args.publisher)
                now = int(time.time())
                with coordinator_ledger(args.root) as receipts:
                    state = receipts._read(KEY)
                if state["active"] is not None:
                    # Reader closure and application commits are verified; no automatic replay.
                    result = reconcile_active(args.root, adapter=adapter, now=now)
                else:
                    result = tick(args.root, policy_path=args.policy, now=now, adapter=adapter)
    print(encode(result))


if __name__ == "__main__":
    main()

import copy
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shlex
import subprocess
import tempfile
import unittest

import bakata_ops_targets as targets
import bakata_ops_release as plan
import bakata_ops_direct_release as direct
import bakata_ops_release_identity as identity
import bakata_prod_upstream as upstream
import bakata_prod_boot as boot
from unittest.mock import patch

RELEASE = PurePosixPath("/srv/bakata/releases/" + "a" * 40 + "-" + "b" * 64)


def inventory():
    hosts=[]; nodes=[]
    for d in targets.DESTINATIONS.values():
        hosts.append({"arn":d.lightsail_arn,"name":d.lightsail_name,
                      "privateIpAddress":d.private_ip,"location":{"regionName":targets.REGION},
                      "state":{"name":"running"}})
        nodes.append({"InstanceId":d.managed_instance,"IPAddress":d.private_ip,
                      "ResourceType":"ManagedInstance","PlatformType":"Linux","PingStatus":"Online"})
    return {"account":targets.ACCOUNT,"region":targets.REGION,"lightsail":hosts,"ssm":nodes}


class ReleaseTargetTests(unittest.TestCase):
    def test_single_registry_matches_replacement_identity(self):
        # Independent anchors: these values come from live AWS, not from the registry.
        self.assertEqual(targets.PRODUCTION.lightsail_name,"bakata-prod-4gb")
        self.assertEqual(targets.PRODUCTION.lightsail_arn,
                         "arn:aws:lightsail:us-east-1:765761474007:Instance/fa908313-c55c-4283-9b07-30ef3c125155")
        self.assertEqual(targets.PRODUCTION.private_ip,"172.26.7.217")
        self.assertEqual(targets.PRODUCTION.managed_instance,"mi-00a0a0f9c8820db5c")
        self.assertEqual(targets.PRODUCTION.hostname,"ip-172-26-7-217")
        self.assertEqual(plan.TARGETS["production"],"bakata-prod-4gb")
        self.assertEqual(plan.TARGET_BINDINGS["production"]["lightsail_name"],"bakata-prod-4gb")
        self.assertEqual(plan.TARGETS["qa"],"bakata-qa")
        with self.assertRaisesRegex(ValueError,"target-not-provisioned"):
            targets.destination("qa")
        node="mi-00a0a0f9c8820db5c"
        self.assertEqual(direct.target_digest("production"),direct.digest({
            "account":"765761474007","region":"us-east-1",
            "environment":"production","managed_instance":node}))
        self.assertEqual(identity.expected_role("production")["managed_instance"],node)
        r=targets.validate_inventory("production",**inventory())
        self.assertEqual(r["inventory_correlation"],"matched")
        self.assertFalse(r["host_identity_verified"])
        self.assertFalse(r["deployment_authorized"])
        self.assertFalse(r["execution_enabled"])

    def test_control_live_literals_follow_single_registry(self):
        root = Path(__file__).resolve().parents[1]
        prod = targets.PRODUCTION
        node, name, hostname, ip = (prod.managed_instance, prod.logical_instance,
                                   prod.hostname, prod.private_ip)
        for relative, literal in (
                ("infra/ops-control/collect_bcs.py", f'NODE = "{node}"'),
                ("infra/ops-control/release_ledger.py", f'PROD_NODE = "{node}"'),
                ("infra/ops-control/backup_receipts.py", f'CANDIDATE = "{name}"'),
                ("scripts/bakata_prod_upstream.py", f'HOST = "{hostname}"'),
                ("scripts/bakata_scheduler_runner.py", f'HOST = "{hostname}"'),
                ("scripts/commercial_go_readonly.py", f'HOST = "{hostname}"')):
            self.assertIn(literal, (root / relative).read_text(encoding="utf-8"), relative)
        composite = json.loads((root / "infra/ops-control/bakata-composite-runtime-v1.json").read_text())
        self.assertEqual(composite["managed_node"], node)
        binding = json.loads((root / "infra/ops-control/prod-deploy-adapter-binding.json").read_text())
        self.assertEqual(binding["managed_node"], node)
        self.assertEqual(binding["hostname"], hostname)
        self.assertEqual(binding["lightsail_arn"], prod.lightsail_arn)
        retired = {row["id"] for row in binding["cloud_inventory"]["retired_ssm_nodes"]}
        self.assertEqual(retired, set())  # deregistered 2026-12-15
        collectors = (root / "infra/ops-control/collectors-template.json").read_text()
        self.assertIn(f":{node}\"", collectors)
        self.assertNotIn("mi-071156ed6317fad48", collectors)
        for relative in ("infra/nginx/bakata-prod-prelaunch.conf", "infra/nginx/bakata-prod-mvp-admin.conf"):
            self.assertNotIn("172.26.0.229", (root / relative).read_text(encoding="utf-8"), relative)
            self.assertIn(f"listen {ip}:", (root / relative).read_text(encoding="utf-8"), relative)

    def test_composite_contract_matches_upstream_identity(self):
        root = Path(__file__).resolve().parents[1]
        identity = json.loads((root / "infra/ops-control/bakata-composite-runtime-v1.json").read_text())["identity"]
        wp, db = identity["containers"]["wordpress"], identity["containers"]["database"]
        self.assertEqual(wp["name"], upstream.WP)
        self.assertEqual(wp["purpose_label"], upstream.PURPOSE)
        self.assertEqual("wordpress@" + wp["image"], upstream.WP_IMAGE)
        self.assertEqual(db["name"], upstream.DB)
        self.assertEqual("mariadb@" + db["image"], upstream.DB_IMAGE)
        self.assertEqual(identity["network"]["name"], upstream.NETWORK)
        self.assertEqual(identity["volumes"]["wordpress"], upstream.WP_VOLUME)
        self.assertEqual(identity["volumes"]["database"], upstream.DB_VOLUME)
        profile = wp["commerce_profile"]
        self.assertIs(profile["reviewed"], True)
        self.assertIs(profile["opt_in"], True)
        self.assertEqual(profile["network"]["name"], upstream.COMMERCE.network)
        self.assertIs(profile["network"]["internal"], True)
        self.assertEqual(profile["network"]["subnet"], str(upstream.COMMERCE.subnet))
        self.assertEqual(profile["network"]["wordpress_address"], upstream.COMMERCE.address)
        self.assertEqual(profile["mount"], {"type": "bind",
                                            "source": upstream.COMMERCE.mount_source,
                                            "target": upstream.COMMERCE.mount_target,
                                            "read_only": True})

    def test_retired_production_binding_cannot_be_reused(self):
        old_node = "mi-03c850e1e5e8f0cc5"
        old_digest = direct.digest({"account": targets.ACCOUNT, "region": targets.REGION,
                                    "environment": "production", "managed_instance": old_node})
        self.assertNotEqual(direct.target_digest("production"), old_digest)
        obs = inventory()
        obs["lightsail"][0].update(name="bakata-dev-2gb", privateIpAddress="172.26.1.7",
                                    arn="arn:aws:lightsail:us-east-1:765761474007:Instance/07518253-92de-442a-9895-a00cc3522110")
        obs["ssm"][0].update(InstanceId=old_node, IPAddress="172.26.1.7")
        with self.assertRaises(ValueError):
            targets.validate_inventory("production", **obs)
        self.assertEqual(plan.TARGET_BINDINGS["production"]["activation"], "not-configured")

    def test_wrong_target_and_ambiguous_inventory(self):
        for target in ("dev","bakata-dev-2gb","bakata-prod-2gb",None,[]):
            with self.assertRaises(ValueError):
                targets.validate_inventory(target,**inventory())
        for field in ("lightsail","ssm"):
            obs=inventory()
            obs[field].append(copy.deepcopy(obs[field][0]))
            with self.assertRaises(ValueError):
                targets.validate_inventory("production",**obs)

    def test_inventory_drift_rejected(self):
        for field,value in (("arn","wrong"),("name","bakata-dev-2gb"),("privateIpAddress","172.26.4.126"),
                            ("state",{"name":"stopped"}),("location",{"regionName":"us-east-2"})):
            obs=inventory();obs["lightsail"][0][field]=value
            with self.assertRaises(ValueError):
                targets.validate_inventory("production",**obs)
        for field,value in (("IPAddress","172.26.4.126"),("InstanceId","mi-0a10430256ad6f22d"),
                            ("InstanceId","mi-071156ed6317fad48"),
                            ("PingStatus","ConnectionLost"),("PlatformType","Windows")):
            obs=inventory();obs["ssm"][0][field]=value
            with self.assertRaises(ValueError):
                targets.validate_inventory("production",**obs)
        for field in ("account","region"):
            obs=inventory();obs[field]="wrong"
            with self.assertRaises(ValueError):
                targets.validate_inventory("production",**obs)

    def test_production_vhost_does_not_expose_application_port_or_legacy_host(self):
        source = (Path(__file__).resolve().parents[1] / "infra/nginx/bakata-prod.conf").read_text()
        self.assertIn("listen 80 default_server;", source)
        self.assertIn("listen 443 ssl default_server;", source)
        self.assertIn("ssl_reject_handshake on;", source)
        self.assertIn("server_name bakata.store www.bakata.store;", source)
        self.assertEqual(source.count("proxy_pass "), 1)
        self.assertIn("proxy_pass http://127.0.0.1:8080;", source)
        self.assertIn("proxy_set_header X-Forwarded-For $remote_addr;", source)
        self.assertNotIn("$proxy_add_x_forwarded_for", source)
        self.assertIn("proxy_set_header X-Forwarded-Proto https;", source)
        self.assertIn('proxy_set_header Forwarded "";', source)
        self.assertIn("ssl_protocols TLSv1.2 TLSv1.3;", source)
        self.assertIn("access_log off;", source)
        self.assertIn("location = /wp-config.php { return 404; }", source)
        self.assertNotIn("dev.bakata.store", source)
        self.assertNotIn("qa.bakata.store", source)


def upstream_fixture():
    net = {"Name": upstream.NETWORK, "Internal": True, "Driver": "bridge",
           "Id": "1" * 64, "IPAM": {"Config": [{"Subnet": str(upstream.SUBNET)}]},
           "Containers": {}}
    rows = []
    for name, image, ident, addr, volume, dest, ports in (
            (upstream.WP, upstream.WP_IMAGE, "wp-id", "172.19.0.3",
             upstream.WP_VOLUME, "/var/www/html", upstream.WP_PORTS),
            (upstream.DB, upstream.DB_IMAGE, "db-id", "172.19.0.2",
             upstream.DB_VOLUME, "/var/lib/mysql", upstream.DB_PORTS)):
        net["Containers"][ident] = {"Name": name, "IPv4Address": addr + "/16"}
        mounts = [{"Destination": dest, "Type": "volume", "Name": volume, "RW": True}]
        if name == upstream.WP:
            for relative in ("wp-content/themes/bakata", "wp-content/plugins/bakata-core"):
                mounts.append({"Destination": dest + "/" + relative, "Type": "bind",
                               "Source": str(RELEASE / relative), "RW": False})
        rows.append({"id": ident, "name": "/" + name, "image": image,
                     "purpose": upstream.PURPOSE, "running": True,
                     "network": upstream.NETWORK, "ports": ports,
                     "networks": {upstream.NETWORK: {"IPAddress": addr, "NetworkID": net["Id"]}},
                     "mounts": mounts})
    return net, *rows


def commerce_fixture():
    net, wp, db = upstream_fixture()
    commerce = {"Name": upstream.COMMERCE.network, "Internal": True, "Driver": "bridge",
                "Id": "2" * 64,
                "IPAM": {"Config": [{"Subnet": str(upstream.COMMERCE.subnet)}]},
                "Containers": {wp["id"]: {"Name": upstream.WP,
                                          "IPv4Address": upstream.COMMERCE.address + "/28"}}}
    wp["networks"][upstream.COMMERCE.network] = {
        "IPAddress": upstream.COMMERCE.address, "NetworkID": commerce["Id"]}
    wp["mounts"].append({"Destination": upstream.COMMERCE.mount_target,
                         "Type": "bind", "Source": upstream.COMMERCE.mount_source,
                         "RW": False})
    return net, wp, db, commerce


@unittest.skipUnless(os.name == "posix", "release pointer custody requires POSIX")
class ReleasePointerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.releases = self.root / "releases"
        self.releases.mkdir()
        self.current = self.root / "current"
        self.commit = "a" * 40
        self.release = self.make_release()

    def tearDown(self):
        self.temp.cleanup()

    def make_release(self, name=None, raw=None):
        raw = raw if raw is not None else json.dumps(
            {"schema": "bakata-composite-runtime-v1", "source_commit": self.commit,
             "files": []}, sort_keys=True, separators=(",", ":")).encode()
        target = self.releases / (name or (self.commit + "-" + hashlib.sha256(raw).hexdigest()))
        target.mkdir()
        (target / "runtime-manifest.json").write_bytes(raw)
        return target

    def test_exact_pointer_and_manifest_identity(self):
        os.symlink(self.release, self.current)
        resolved = upstream.resolve_release(self.current, self.releases, os.geteuid())
        self.assertEqual(resolved, self.release)
        self.assertFalse(resolved.is_symlink())

    def test_relative_escaping_or_missing_pointer_rejected(self):
        with self.assertRaises(ValueError):
            upstream.resolve_release(self.current, self.releases, os.geteuid())
        self.current.symlink_to("releases/" + self.release.name)
        with self.assertRaises(ValueError):
            upstream.resolve_release(self.current, self.releases, os.geteuid())
        self.current.unlink()
        outside = self.root / "outside"
        outside.mkdir()
        self.current.symlink_to(outside)
        with self.assertRaises(ValueError):
            upstream.resolve_release(self.current, self.releases, os.geteuid())

    def test_invalid_manifest_or_wrong_identity_rejected(self):
        os.symlink(self.release, self.current)
        manifest = self.release / "runtime-manifest.json"
        original = manifest.read_bytes()
        for raw in (b'{"schema":"wrong"}',
                    b'{"schema":"bakata-composite-runtime-v1","source_commit":"'
                    + b"a" * 40 + b'","source_commit":"' + b"a" * 40 + b'"}',
                    original.replace(b"bakata-composite-runtime-v1", b"other-schema")):
            manifest.write_bytes(raw)
            with self.assertRaises(ValueError):
                upstream.resolve_release(self.current, self.releases, os.geteuid())
        manifest.write_bytes(original)
        self.current.unlink()
        other = self.make_release(self.commit + "-" + "0" * 64)
        self.current.symlink_to(other)
        with self.assertRaises(ValueError):
            upstream.resolve_release(self.current, self.releases, os.geteuid())


class PrivateUpstreamTests(unittest.TestCase):
    def test_resolves_wordpress_not_database(self):
        self.assertEqual(upstream.resolve(*upstream_fixture(), RELEASE), "172.19.0.3:80")

    def test_rejects_drift(self):
        for field, value in (("name", "/unknown"), ("image", "wordpress:latest"),
                             ("running", False), ("purpose", "unknown"),
                             ("ports", {"80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "80"}]})):
            net, wp, db = upstream_fixture()
            wp[field] = value
            with self.assertRaises(ValueError):
                upstream.resolve(net, wp, db, RELEASE)
        for mutation in ("noninternal", "foreign-member", "external-network",
                         "wrong-address", "mutable-release", "wrong-volume", "wrong-subnet"):
            net, wp, db = upstream_fixture()
            if mutation == "noninternal":
                net["Internal"] = False
            elif mutation == "foreign-member":
                net["Containers"]["foreign"] = {}
            elif mutation == "external-network":
                wp["networks"]["other"] = {}
            elif mutation == "wrong-address":
                wp["networks"][upstream.NETWORK]["IPAddress"] = "192.0.2.1"
            elif mutation == "mutable-release":
                wp["mounts"][1]["RW"] = True
            elif mutation == "wrong-volume":
                db["mounts"][0]["Name"] = "unknown"
            else:
                net["IPAM"]["Config"][0]["Subnet"] = "172.21.0.0/16"
            with self.assertRaises(ValueError):
                upstream.resolve(net, wp, db, RELEASE)

    def test_commerce_profile_is_opt_in_and_exact(self):
        self.assertEqual(upstream.resolve(*upstream_fixture(), RELEASE), "172.19.0.3:80")
        net, wp, db, commerce = commerce_fixture()
        self.assertEqual(upstream.resolve(net, wp, db, RELEASE, commerce), "172.19.0.3:80")
        mutations = {
            "third-network": lambda n, w, d, c: w["networks"].update({"other": {}}),
            "wrong-commerce-address": lambda n, w, d, c: w["networks"][
                upstream.COMMERCE.network].update(IPAddress="172.30.246.4"),
            "commerce-not-internal": lambda n, w, d, c: c.update(Internal=False),
            "wrong-commerce-driver": lambda n, w, d, c: c.update(Driver="host"),
            "wrong-commerce-name": lambda n, w, d, c: c.update(Name="other"),
            "wrong-commerce-subnet": lambda n, w, d, c: c["IPAM"]["Config"][0].update(
                Subnet="172.30.247.0/28"),
            "commerce-mount-source": lambda n, w, d, c: next(
                m for m in w["mounts"] if m["Destination"] == upstream.COMMERCE.mount_target
            ).update(Source="/etc/other"),
            "commerce-mount-rw": lambda n, w, d, c: next(
                m for m in w["mounts"] if m["Destination"] == upstream.COMMERCE.mount_target
            ).update(RW=True),
            "commerce-mount-type": lambda n, w, d, c: next(
                m for m in w["mounts"] if m["Destination"] == upstream.COMMERCE.mount_target
            ).update(Type="volume"),
            "commerce-mount-target": lambda n, w, d, c: next(
                m for m in w["mounts"] if m["Destination"] == upstream.COMMERCE.mount_target
            ).update(Destination="/run/other"),
            "commerce-mount-missing": lambda n, w, d, c: w["mounts"].pop(),
            "commerce-endpoint-missing": lambda n, w, d, c: c["Containers"].pop(w["id"]),
            "commerce-endpoint-address": lambda n, w, d, c: c["Containers"][
                w["id"]].update(IPv4Address="172.30.246.9/28"),
            "commerce-binding-network": lambda n, w, d, c: w["networks"][
                upstream.COMMERCE.network].update(NetworkID="other"),
            "database-attached": lambda n, w, d, c: d["networks"].update(
                {upstream.COMMERCE.network: {"IPAddress": "172.30.246.4"}}),
        }
        for label, mutation in mutations.items():
            with self.subTest(profile=label):
                net, wp, db, commerce = commerce_fixture()
                mutation(net, wp, db, commerce)
                with self.assertRaises(ValueError):
                    upstream.resolve(net, wp, db, RELEASE, commerce)
        net, wp, db, commerce = commerce_fixture()
        wp["mounts"].pop()
        with self.assertRaises(ValueError):
            upstream.resolve(net, wp, db, RELEASE, commerce)
        net, wp, db, commerce = commerce_fixture()
        with self.assertRaises(ValueError):
            upstream.resolve(net, wp, db, RELEASE)  # profile requires its network object
        net, wp, db = upstream_fixture()
        with self.assertRaises(ValueError):
            upstream.resolve(net, wp, db, RELEASE, commerce_fixture()[3])

    def test_rejects_noncanonical_network_ids(self):
        # Empty/missing IDs must not reconcile by equality alone.
        net, wp, db = upstream_fixture()
        net.update(Id="")
        wp["networks"][upstream.NETWORK].update(NetworkID="")
        db["networks"][upstream.NETWORK].update(NetworkID="")
        with self.assertRaises(ValueError):
            upstream.resolve(net, wp, db, RELEASE)
        net, wp, db = upstream_fixture()
        wp["networks"][upstream.NETWORK].pop("NetworkID")
        with self.assertRaises(ValueError):
            upstream.resolve(net, wp, db, RELEASE)
        net, wp, db, commerce = commerce_fixture()
        commerce.update(Id="")
        wp["networks"][upstream.COMMERCE.network].update(NetworkID="")
        with self.assertRaises(ValueError):
            upstream.resolve(net, wp, db, RELEASE, commerce)
        net, wp, db, commerce = commerce_fixture()
        wp["networks"][upstream.COMMERCE.network].pop("NetworkID")
        with self.assertRaises(ValueError):
            upstream.resolve(net, wp, db, RELEASE, commerce)

    def test_socket_and_proxy_are_local_and_separated(self):
        root = Path(__file__).resolve().parents[1] / "infra/nginx/systemd"
        sock = (root / "bakata-wordpress-upstream.socket").read_text()
        proxy = (root / "bakata-wordpress-upstream.service").read_text()
        prep = (root / "bakata-wordpress-upstream-prepare.service").read_text()
        self.assertIn("ListenStream=127.0.0.1:8080", sock)
        self.assertEqual(sock.count("ListenStream="), 1)
        self.assertIn("DynamicUser=yes", proxy)
        self.assertIn("IPAddressDeny=any", proxy)
        self.assertIn("IPAddressAllow=127.0.0.0/8 " + str(upstream.SUBNET), proxy)
        self.assertIn("EnvironmentFile=/run/bakata-wordpress-upstream/endpoint.env", proxy)
        self.assertNotIn("docker.sock", proxy)
        self.assertIn("RemainAfterExit=yes", prep)
        self.assertIn("RuntimeDirectory=bakata-wordpress-upstream", prep)
        self.assertIn("BindsTo=bakata-wordpress-upstream-prepare.service", sock)
        self.assertIn("BindsTo=bakata-wordpress-upstream-prepare.service", proxy)

    @unittest.skipUnless(os.name == "posix", "requires POSIX sh")
    def test_entry_proxy_reads_only_the_primary_network_address(self):
        # WordPress also joins the commerce network; ranging over every network glues both addresses.
        unit = (Path(__file__).resolve().parents[1]
                / "infra/prod4gb/bakata-wp-proxy.service").read_text(encoding="utf-8")
        line = next(row for row in unit.splitlines() if row.startswith("ExecStartPre="))
        shell, flag, command, *args = shlex.split(line.split("=", 1)[1])
        command = command.replace("/usr/bin/docker", "docker").replace("/run/bakata-wp-ip", "ip")
        template = '{{with index .NetworkSettings.Networks "%s"}}{{.IPAddress}}{{end}}' % upstream.NETWORK

        def start(primary):
            stub = ("sleep() { :; }; docker() { [ \"$1 $2 $4\" = 'inspect -f %s' ] || return 1; "
                    "if [ \"$3\" = %s ]; then echo '%s'; else echo 172.30.246.3172.19.0.3; fi; }; "
                    % (upstream.WP, shlex.quote(template), primary))
            code = subprocess.run([shell, flag, stub + command, *args], cwd=folder).returncode
            return code, (Path(folder) / "ip").read_text()

        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "ip").write_text("prior\n")
            for missing in ("", "invalid IP"):
                self.assertEqual(start(missing), (1, "prior\n"))
            self.assertEqual(start(upstream.WP_ADDRESS), (0, upstream.WP_ADDRESS + "\n"))


class OrderedBootTests(unittest.TestCase):
    def fixture(self):
        net, wp, db = upstream_fixture()
        net["Containers"] = {}
        for row in (wp, db):
            row.update(running=False, restart="no")
            # Real stopped inspect: saved endpoint, no live address.
            row["networks"][upstream.NETWORK]["IPAddress"] = ""
        return net, wp, db

    def commerce_fixture(self):
        net, wp, db, commerce = commerce_fixture()
        net["Containers"] = {}
        wp["networks"][upstream.NETWORK]["IPAddress"] = ""
        wp["networks"][upstream.COMMERCE.network]["IPAddress"] = ""
        commerce["Containers"][wp["id"]]["IPv4Address"] = ""
        for row in (wp, db):
            row.update(running=False, restart="no")
        return net, wp, db, commerce

    def test_stopped_pinned_containers_can_boot(self):
        self.assertEqual(boot.validate_pinned(*self.fixture(), RELEASE), (False, False))
        net, wp, db = self.fixture()
        wp["restart"] = "unless-stopped"
        self.assertEqual(boot.validate_pinned(net, wp, db, RELEASE), (False, False))

    def test_stopped_commerce_profile_keeps_saved_config_without_live_ip(self):
        net, wp, db, commerce = self.commerce_fixture()
        # Docker clears the live address while stopped; the saved profile passes.
        self.assertEqual(boot.validate_pinned(net, wp, db, RELEASE, commerce),
                         (False, False))
        # An omitted live endpoint is also a real stopped shape; the saved
        # read-only mount is still validated.
        net, wp, db, _ = self.commerce_fixture()
        wp["networks"].pop(upstream.COMMERCE.network)
        self.assertEqual(boot.validate_pinned(net, wp, db, RELEASE), (False, False))

    def test_stopped_commerce_profile_drift_is_rejected(self):
        mutations = {
            "network-omitted-with-commerce": lambda n, w, d, c: (
                w["networks"].pop(upstream.COMMERCE.network), w["mounts"].pop()),
            "not-internal": lambda n, w, d, c: c.update(Internal=False),
            "wrong-subnet": lambda n, w, d, c: c["IPAM"]["Config"][0].update(
                Subnet="172.30.247.0/28"),
            "wrong-address": lambda n, w, d, c: w["networks"][
                upstream.COMMERCE.network].update(IPAddress="172.30.246.4"),
            "wrong-endpoint-address": lambda n, w, d, c: c["Containers"][
                w["id"]].update(IPv4Address="172.30.246.9/28"),
            "third-network": lambda n, w, d, c: w["networks"].update({"other": {}}),
            "mount-missing": lambda n, w, d, c: w["mounts"].pop(),
            "mount-source": lambda n, w, d, c: w["mounts"][-1].update(
                Source="/etc/other"),
            "mount-rw": lambda n, w, d, c: w["mounts"][-1].update(RW=True),
            "database-attached": lambda n, w, d, c: d["networks"].update(
                {upstream.COMMERCE.network: {"IPAddress": "172.30.246.4"}}),
        }
        for label, mutation in mutations.items():
            with self.subTest(profile=label):
                net, wp, db, commerce = self.commerce_fixture()
                mutation(net, wp, db, commerce)
                with self.assertRaises(ValueError):
                    boot.validate_pinned(net, wp, db, RELEASE, commerce)

    def test_running_commerce_still_requires_the_exact_live_address(self):
        net, wp, db, commerce = commerce_fixture()
        for row in (wp, db):
            row.update(running=True, restart="no")
        self.assertEqual(boot.validate_pinned(net, wp, db, RELEASE, commerce),
                         (True, True))
        wp["networks"][upstream.COMMERCE.network]["IPAddress"] = ""
        with self.assertRaises(ValueError):
            boot.validate_pinned(net, wp, db, RELEASE, commerce)

    def test_database_ready_uses_registered_container(self):
        with patch.object(boot, "command") as command:
            self.assertTrue(boot.database_ready())
        command.assert_called_once_with(boot.DOCKER, "exec", upstream.DB,
                                        "healthcheck.sh", "--connect", "--innodb_initialized",
                                        timeout=8)

    def test_boot_rejects_identity_or_public_container(self):
        for key, value in (("name", "/replacement"), ("image", "wordpress:latest"),
                           ("restart", "always"),
                           ("ports", {"80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "80"}]})):
            net, wp, db = self.fixture()
            wp[key] = value
            with self.assertRaises(ValueError):
                boot.validate_pinned(net, wp, db, RELEASE)

    def test_boot_rejects_mount_from_other_release(self):
        net, wp, db = self.fixture()
        wp["mounts"][1]["Source"] = str(
            RELEASE.parent / ("c" * 40 + "-" + "d" * 64) / "wp-content/themes/bakata")
        with self.assertRaises(ValueError):
            boot.validate_pinned(net, wp, db, RELEASE)

    def test_ordered_boot_and_rollback(self):
        calls = []
        def record(*args, **kwargs):
            calls.append(args)
        def ready(check):
            if check == boot.wordpress_ready:
                raise RuntimeError("injected")
        with patch.object(boot.upstream, "resolve_release", return_value=RELEASE), \
             patch.object(boot, "inventory", return_value=(False, False)), \
             patch.object(boot, "command", side_effect=record), \
             patch.object(boot, "retry", side_effect=ready):
            with self.assertRaises(RuntimeError):
                boot.start()
        self.assertEqual(calls, [(boot.DOCKER, "start", boot.upstream.DB),
                                 (boot.DOCKER, "start", boot.upstream.WP),
                                 (boot.DOCKER, "stop", "--time", "20", boot.upstream.WP),
                                 (boot.DOCKER, "stop", "--time", "20", boot.upstream.DB)])

    def test_ordering_and_renewal_hook(self):
        root = Path(__file__).resolve().parents[1]
        units = root / "infra/nginx/systemd"
        runtime = (units / "bakata-prod-runtime.service").read_text()
        prep = (units / "bakata-wordpress-upstream-prepare.service").read_text()
        sock = (units / "bakata-wordpress-upstream.socket").read_text()
        nginx = (units / "nginx.service.d/bakata-runtime.conf").read_text()
        self.assertIn("After=docker.service", runtime)
        self.assertIn("After=docker.service bakata-prod-runtime.service", prep)
        self.assertIn("DefaultDependencies=no", sock)
        self.assertNotIn("WantedBy=sockets.target", sock)
        self.assertIn("After=bakata-wordpress-upstream.socket", nginx)
        hook = (root / "infra/letsencrypt/reload-bakata-prod.sh").read_text()
        self.assertIn("/etc/letsencrypt/live/bakata.store", hook)
        self.assertLess(hook.index("nginx -t"), hook.index("systemctl reload nginx"))


class PrelaunchBoundaryTests(unittest.TestCase):
    def test_separate_destination_listeners(self):
        root = Path(__file__).resolve().parents[1] / "infra/nginx"
        source = (root / "bakata-prod-prelaunch.conf").read_text()
        public, private = source.split("# Private preview:")
        self.assert_destination_listeners(public, private)
        self.assertNotIn("proxy_pass", public)
        self.assertNotIn("fastcgi_pass", public)
        self.assertNotIn("include ", public)
        self.assertIn("location = / {", public)
        self.assertIn("limit_except GET { deny all; }", public)
        self.assertIn("try_files /index.html =503;", public)
        self.assertIn("return 503;", public)
        self.assertIn("noindex, nofollow, noarchive", public)
        self.assertIn("form-action 'none'", public)
        self.assertIn("/.well-known/acme-challenge/", public)
        self.assertEqual(private.count("proxy_pass "), 1)
        self.assertIn("proxy_pass http://127.0.0.1:8080;", private)
        self.assertNotIn(f"{targets.PRODUCTION.private_ip}:", private)
        self.assertNotIn("real_ip_header", source)
        self.assertNotIn("set_real_ip_from", source)

    def assert_destination_listeners(self, public, private):
        for block, address in ((public, targets.PRODUCTION.private_ip), (private, "127.0.0.1")):
            listeners = []
            for line in block.splitlines():
                directive = line.split("#", 1)[0].strip()
                if directive.startswith("listen "):
                    self.assertTrue(directive.endswith(";"))
                    listeners.append(directive[:-1].split()[1])
            self.assertCountEqual(listeners, [address + ":80"] * 2 +
                                             [address + ":443"] * 3)

    def test_listener_boundary_rejects_wrong_address(self):
        root = Path(__file__).resolve().parents[1] / "infra/nginx"
        source = (root / "bakata-prod-prelaunch.conf").read_text()
        public, private = source.split("# Private preview:")
        ip = targets.PRODUCTION.private_ip
        for old, new in ((ip + ":80", "0.0.0.0:80"),
                         (ip + ":443", "127.0.0.1:443")):
            with self.assertRaises(AssertionError):
                self.assert_destination_listeners(public.replace(old, new, 1), private)
        with self.assertRaises(AssertionError):
            self.assert_destination_listeners(public, private.replace("127.0.0.1:443",
                                                                     ip + ":443", 1))
        with self.assertRaises(AssertionError):
            self.assert_destination_listeners(public.replace(f"listen {ip}:80;", "", 1),
                                              private)

    def test_static_page_does_not_collect_or_execute(self):
        root = Path(__file__).resolve().parents[1] / "infra/nginx"
        page = (root / "prelaunch/index.html").read_text(encoding="utf-8").lower()
        self.assertIn('lang="es-co"', page)
        self.assertIn("pedidos y los pagos no están disponibles", page)
        for item in ("<script", "<form", "<iframe", "http://", "https://",
                     "<input", "fetch(", "<img"):
            self.assertNotIn(item, page)


class MvpAdminBoundaryTests(unittest.TestCase):
    def test_showcase_only_adds_public_reading_to_the_installed_vhost(self):
        root = Path(__file__).resolve().parents[1] / "infra/nginx"
        closed, shown = ((root / name).read_text(encoding="utf-8") for name in (
            "bakata-prod-mvp-admin-https.conf", "bakata-prod-showcase.conf"))
        cut = shown.index("    # Every picture uploaded")
        same, public = shown[shown.index("server {"):cut], shown[cut:]
        start = same.index("        # Visitors keep them")
        added = same[start:same.index("    }", start)]
        self.assertEqual(set(row.split()[0] for row in added.splitlines()), {"#", "add_header"})
        self.assertEqual(same.replace(added, "", 1), closed[:closed.index("    location = / {")])
        # Defined by the port 80 file; nginx refuses a second definition.
        self.assertNotIn("zone=bakata_mvp_login:", shown)
        self.assertIn("limit_except GET { deny all; }", public)
        self.assertEqual(public.count("proxy_pass"), 2)  # Pages and uploaded pictures.
        for name in ("wc-ajax", "wc-api", "rest_route", "add-to-cart", "author", "preview"):
            self.assertIn(name, public)
        for path in ("/wp-content/uploads/bakata-dropi/", "/wp-content/uploads/woocommerce_uploads/", "/wp-content/", "/wp-includes/", "/wp-admin/"):
            self.assertRegex(public, r"location (?:\^~ )?" + path + r" \{ return 404; \}")

    def test_public_routes_and_native_auth_contract(self):
        root = Path(__file__).resolve().parents[1] / "infra/nginx"
        config = (root / "bakata-prod-mvp-admin.conf").read_text()
        public, private = config.split("# Private preview:")
        PrelaunchBoundaryTests().assert_destination_listeners(public, private)
        self.assertIn("location = /wp-login.php", public)
        self.assertIn("limit_req zone=bakata_mvp_login", public)
        self.assertIn("location = /wp-admin/", public)
        self.assertIn("location ^~ /wp-json/", public)
        self.assertIn("location / {\n        return 503;", public)
        self.assertIn("try_files /index.html =503;", public)
        self.assertNotIn("wp-content/uploads/", public)
        self.assertNotIn("http_cookie", public)
        self.assertNotIn("location ~ \\.php", public)
        self.assertEqual(public.count("proxy_pass http://127.0.0.1:8080;"), 5)
        guard = (root / "prelaunch/bakata-mvp-admin-guard.php").read_text()
        for item in ("current_user_can('manage_options')", "wp_doing_ajax()",
                     "'admin-post.php'", "'async-upload.php'",
                     "rest_authentication_errors", "is_wp_error($result)",
                     "wp_is_application_passwords_available"):
            self.assertIn(item, guard)
        self.assertIn("['response' => 403]", guard)

    def test_php_guard_fixtures(self):
        import shutil
        import subprocess
        php = shutil.which("php")
        if not php:
            self.skipTest("PHP CLI unavailable; run standalone fixture in PHP environment")
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run([php, str(root / "scripts/test-mvp-admin-guard.php")],
                                check=True, capture_output=True, text=True)
        self.assertIn("MVP_ADMIN_GUARD_FIXTURES_PASS", result.stdout)

    def test_private_media_uses_an_existing_admin_route(self):
        import re
        root = Path(__file__).resolve().parents[1] / "infra/nginx"
        public = (root / "bakata-prod-mvp-admin.conf").read_text().split("# Private preview:")[0]
        scripts = re.search(r"location ~ \^/wp-admin/\(\?:([a-z|-]+)\)", public)
        self.assertIsNotNone(scripts)
        self.assertIn("index", scripts.group(1).split("|"))
        self.assertNotIn("bakata_private_media", public)

    def test_private_media_script(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("Node unavailable; run scripts/test-private-dropi-media-script.cjs")
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run([node, str(root / "scripts/test-private-dropi-media-script.cjs")],
                                check=True, capture_output=True, text=True)
        self.assertIn("PRIVATE_MEDIA_SCRIPT_PASS", result.stdout)

    def test_private_media_fixtures(self):
        import os
        import shutil
        import subprocess
        php = shutil.which("php")
        if not php:
            self.skipTest("PHP CLI unavailable; run standalone fixtures in PHP environment")
        root = Path(__file__).resolve().parents[1]
        fixtures = {"test-private-dropi-media": "PRIVATE_MEDIA_FILENAME_CASES_PASS",
                    "test-private-dropi-media-admin": "PRIVATE_MEDIA_ADMIN_PASS",
                    "test-private-dropi-media-loader": "PRIVATE_MEDIA_LOADER_PASS"}
        if os.name == "posix":  # needs symlinks and POSIX realpath()
            fixtures["test-private-dropi-media-authorization"] = \
                "PRIVATE_MEDIA_AUTHORIZATION_FIXTURES_PASS"
        for name, marker in fixtures.items():
            with self.subTest(name):
                result = subprocess.run([php, str(root / "scripts" / (name + ".php"))],
                                        check=True, capture_output=True, text=True)
                self.assertIn(marker, result.stdout)


if __name__=="__main__":
    unittest.main()

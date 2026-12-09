import copy
from pathlib import Path
import unittest

import bakata_ops_targets as targets
import bakata_ops_release as plan
import bakata_ops_direct_release as direct
import bakata_ops_release_identity as identity
import bakata_prod_upstream as upstream
import bakata_prod_boot as boot
from unittest.mock import patch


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
        self.assertEqual(plan.TARGETS["production"],"bakata-prod-2gb")
        self.assertEqual(plan.TARGET_BINDINGS["production"]["lightsail_name"],"bakata-prod-2gb")
        self.assertEqual(plan.TARGET_BINDINGS["qa"]["activation"],"paused")
        for target,node in (("production","mi-071156ed6317fad48"),("qa","mi-0a10430256ad6f22d")):
            self.assertEqual(direct.target_digest(target),direct.digest({
                "account":"765761474007","region":"us-east-1",
                "environment":target,"managed_instance":node}))
            self.assertEqual(identity.expected_role(target)["managed_instance"],node)
            r=targets.validate_inventory(target,**inventory())
            self.assertEqual(r["inventory_correlation"],"matched")
            self.assertFalse(r["host_identity_verified"])
            self.assertFalse(r["deployment_authorized"])
            self.assertFalse(r["execution_enabled"])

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
           "Id": "network-id", "IPAM": {"Config": [{"Subnet": str(upstream.SUBNET)}]},
           "Containers": {}}
    rows = []
    for name, image, ident, addr, volume, dest in (
            (upstream.WP, upstream.WP_IMAGE, "wp-id", "172.20.0.3",
             "bakata-recovery-wp-data-v3-20261208", "/var/www/html"),
            (upstream.DB, upstream.DB_IMAGE, "db-id", "172.20.0.2",
             "bakata-recovery-db-data-v3-20261208", "/var/lib/mysql")):
        net["Containers"][ident] = {"Name": name, "IPv4Address": addr + "/16"}
        mounts = [{"Destination": dest, "Type": "volume", "Name": volume, "RW": True}]
        if name == upstream.WP:
            for relative in ("wp-content/themes/bakata", "wp-content/plugins/bakata-core"):
                mounts.append({"Destination": dest + "/" + relative, "Type": "bind",
                               "Source": upstream.RELEASE + "/" + relative, "RW": False})
        rows.append({"id": ident, "name": "/" + name, "image": image,
                     "purpose": upstream.PURPOSE, "running": True,
                     "network": upstream.NETWORK, "ports": {},
                     "networks": {upstream.NETWORK: {"IPAddress": addr, "NetworkID": net["Id"]}},
                     "mounts": mounts})
    return net, *rows


class PrivateUpstreamTests(unittest.TestCase):
    def test_resolves_wordpress_not_database(self):
        self.assertEqual(upstream.resolve(*upstream_fixture()), "172.20.0.3:80")

    def test_rejects_drift(self):
        for field, value in (("name", "/unknown"), ("image", "wordpress:latest"),
                             ("running", False), ("purpose", "unknown"),
                             ("ports", {"80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "80"}]})):
            net, wp, db = upstream_fixture()
            wp[field] = value
            with self.assertRaises(ValueError):
                upstream.resolve(net, wp, db)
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
                upstream.resolve(net, wp, db)

    def test_socket_and_proxy_are_local_and_separated(self):
        root = Path(__file__).resolve().parents[1] / "infra/nginx/systemd"
        sock = (root / "bakata-wordpress-upstream.socket").read_text()
        proxy = (root / "bakata-wordpress-upstream.service").read_text()
        prep = (root / "bakata-wordpress-upstream-prepare.service").read_text()
        self.assertIn("ListenStream=127.0.0.1:8080", sock)
        self.assertEqual(sock.count("ListenStream="), 1)
        self.assertIn("DynamicUser=yes", proxy)
        self.assertIn("IPAddressDeny=any", proxy)
        self.assertIn("EnvironmentFile=/run/bakata-wordpress-upstream/endpoint.env", proxy)
        self.assertNotIn("docker.sock", proxy)
        self.assertIn("RemainAfterExit=yes", prep)
        self.assertIn("RuntimeDirectory=bakata-wordpress-upstream", prep)
        self.assertIn("BindsTo=bakata-wordpress-upstream-prepare.service", sock)
        self.assertIn("BindsTo=bakata-wordpress-upstream-prepare.service", proxy)


class OrderedBootTests(unittest.TestCase):
    def fixture(self):
        net, wp, db = upstream_fixture()
        net["Containers"] = {}
        for row, ident in ((wp, boot.WP_ID), (db, boot.DB_ID)):
            row.update(id=ident, running=False, restart="no")
        return net, wp, db

    def test_stopped_pinned_containers_can_boot(self):
        self.assertEqual(boot.validate_pinned(*self.fixture()), (False, False))

    def test_boot_rejects_recreated_or_public_container(self):
        for key, value in (("id", "replacement"), ("restart", "always"),
                           ("ports", {"80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "80"}]})):
            net, wp, db = self.fixture()
            wp[key] = value
            with self.assertRaises(ValueError):
                boot.validate_pinned(net, wp, db)

    def test_ordered_boot_and_rollback(self):
        calls = []
        def record(*args, **kwargs):
            calls.append(args)
        def ready(check):
            if check == boot.wordpress_ready:
                raise RuntimeError("injected")
        with patch.object(boot, "inventory", return_value=(False, False)), \
             patch.object(boot, "command", side_effect=record), \
             patch.object(boot, "retry", side_effect=ready):
            with self.assertRaises(RuntimeError):
                boot.start()
        self.assertEqual(calls, [(boot.DOCKER, "start", boot.DB_ID),
                                 (boot.DOCKER, "start", boot.WP_ID),
                                 (boot.DOCKER, "stop", "--time", "20", boot.WP_ID),
                                 (boot.DOCKER, "stop", "--time", "20", boot.DB_ID)])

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
        self.assertNotIn("172.26.0.229:", private)
        self.assertNotIn("real_ip_header", source)
        self.assertNotIn("set_real_ip_from", source)

    def assert_destination_listeners(self, public, private):
        for block, address in ((public, "172.26.0.229"), (private, "127.0.0.1")):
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
        for old, new in (("172.26.0.229:80", "0.0.0.0:80"),
                         ("172.26.0.229:443", "127.0.0.1:443")):
            with self.assertRaises(AssertionError):
                self.assert_destination_listeners(public.replace(old, new, 1), private)
        with self.assertRaises(AssertionError):
            self.assert_destination_listeners(public, private.replace("127.0.0.1:443",
                                                                     "172.26.0.229:443", 1))
        with self.assertRaises(AssertionError):
            self.assert_destination_listeners(public.replace("listen 172.26.0.229:80;", "", 1),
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


if __name__=="__main__":
    unittest.main()

"""Offline checks of C1 installer refusal and scope. No Docker or systemd calls."""
import importlib.util
import sys
from pathlib import Path
import unittest
from unittest.mock import patch, Mock

SERVICE = Path(__file__).resolve().parents[1] / "services/commerce-proxy"
sys.path.insert(0, str(SERVICE))
try:
    spec = importlib.util.spec_from_file_location("c1_install_test", SERVICE / "install_gateway.py")
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
finally:
    sys.path.remove(str(SERVICE))


class C1InstallTests(unittest.TestCase):
    def test_command_ignores_inherited_docker_and_compose_overrides(self):
        with patch.dict(installer.os.environ, {"DOCKER_HOST": "tcp://unexpected", "COMMERCE_IMAGE": "wrong"}), \
             patch.object(installer.subprocess, "run") as run:
            installer.cmd("docker", "compose", "config")
            environment = run.call_args.kwargs["env"]
            self.assertNotIn("DOCKER_HOST", environment)
            self.assertNotIn("COMMERCE_IMAGE", environment)

    def test_image_must_be_immutable(self):
        with patch.object(installer.manage, "inspect") as inspect:
            with self.assertRaises(ValueError):
                installer.local_image("latest")
            inspect.assert_not_called()

    def test_existing_foreign_network_refuses_removal(self):
        net = {"Name": "bakata-commerce-app", "Labels": {}, "Containers": {}}
        with patch.object(installer.manage, "docker", return_value=""), \
             patch.object(installer, "network_info", return_value=[net]):
            with self.assertRaisesRegex(ValueError, "not owned"):
                installer.owned_resources()

    def test_external_client_refuses_removal(self):
        net = {"Name": "bakata-commerce-app", "Labels": {"com.docker.compose.project": installer.PROJECT},
               "Containers": {"foreign-client": {}}}
        with patch.object(installer.manage, "docker", return_value=""), \
             patch.object(installer, "network_info", return_value=[net]):
            with self.assertRaisesRegex(ValueError, "external client"):
                installer.owned_resources()

    def test_scope_no_wordpress_mutation(self):
        source = (SERVICE / "install_gateway.py").read_text()
        for action in ('"network", "connect"', '"network", "disconnect"', '"restart", wordpress',
                       'wp-config.php', '"docker", "cp"'):
            self.assertNotIn(action, source)
        self.assertIn('compose("down")', source)
        self.assertIn('private_custody_retained', source)


if __name__ == "__main__":
    unittest.main()

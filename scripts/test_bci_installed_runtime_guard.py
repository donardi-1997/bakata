import json
from pathlib import Path
import unittest
from unittest.mock import Mock

import test_runtime_installed_github as proof


class NativeIdentityTests(unittest.TestCase):
    def test_changed_ip_is_rejected_before_http_or_cli(self):
        fixture = proof.InstalledRuntimeProof()
        release = Path("fixture-release")
        fixture.current = Mock()
        fixture.current.resolve.return_value = release
        fixture.wp, fixture.network = "fixture-wp", "fixture-network"
        fixture.proxy_address = "172.20.0.3"
        fixture.docker = Mock(return_value=json.dumps([{
            "Config": {"Image": proof.upstream.WP_IMAGE},
            "HostConfig": {"PortBindings": {}},
            "NetworkSettings": {"Networks": {
                fixture.network: {"IPAddress": "172.20.0.9"}}}
        }]).encode())
        fixture.cli = Mock()
        with self.assertRaisesRegex(RuntimeError, "runtime-lost-fixed-proxy-address"):
            fixture.identity(release)
        fixture.docker.assert_called_once_with("inspect", fixture.wp)
        fixture.cli.assert_not_called()


if __name__ == "__main__":
    unittest.main()

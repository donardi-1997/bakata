import importlib.util
from pathlib import Path
import socket
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location(
    "media_reader", Path(__file__).with_name("media_reader.py")
)
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)


class MediaReaderTests(unittest.TestCase):
    def test_unreachable_first_cdn_address_does_not_hide_second(self):
        addresses = ["8.8.4.4", "8.8.8.8"]
        dns = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
            for ip in addresses
        ]
        first, second = Mock(), Mock()
        first.request.side_effect = ConnectionRefusedError
        response = second.getresponse.return_value
        response.status = 200
        headers = {"Content-Type": "image/jpeg", "Content-Length": "4"}
        response.getheader.side_effect = lambda key, default=None: headers.get(key, default)
        response.read.return_value = b"jpeg"

        with patch.object(reader.socket, "getaddrinfo", return_value=dns), \
             patch.object(reader, "PinnedHTTPS", side_effect=[first, second]) as connect:
            self.assertEqual(reader.fetch(f"https://{reader.HOST}/image.jpg"), b"jpeg")
        self.assertEqual([call.args[0] for call in connect.call_args_list], addresses)
        first.close.assert_called_once()
        second.close.assert_called_once()

    def test_content_error_does_not_fail_over(self):
        dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
               for ip in ("8.8.4.4", "8.8.8.8")]
        bad = Mock()
        response = bad.getresponse.return_value
        response.status = 500
        with patch.object(reader.socket, "getaddrinfo", return_value=dns), \
             patch.object(reader, "PinnedHTTPS", return_value=bad) as connect:
            with self.assertRaises(ValueError):
                reader.fetch(f"https://{reader.HOST}/image.jpg")
        self.assertEqual(connect.call_count, 1)

    def test_the_fetch_budget_fits_the_unit_runtime(self):
        unit = Path(__file__).with_name("bakata-dropi-media@.service").read_text(encoding="utf-8")
        limit = int(next(line.split("=", 1)[1] for line in unit.splitlines()
                         if line.startswith("RuntimeMaxSec=")))
        self.assertLess(reader.FETCH_SECONDS, limit)
        self.assertLessEqual(reader.FETCH_SECONDS, 10)


if __name__ == "__main__":
    unittest.main()

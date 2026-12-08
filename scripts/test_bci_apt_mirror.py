import unittest

from bci_apt_mirror import rewrite

SOURCE = ("Types: deb\n"
          "URIs: http://us-east-1.ec2.archive.ubuntu.com/ubuntu/\n"
          "Suites: noble noble-updates noble-backports\n"
          "Components: main universe restricted multiverse\n"
          "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n")


class AptMirrorTests(unittest.TestCase):
    def test_only_uri_changes(self):
        security = SOURCE.replace("noble noble-updates noble-backports", "noble-security")
        third_party = SOURCE.replace("us-east-1.ec2.archive.ubuntu.com", "example.invalid")
        source = SOURCE + "\n" + security + "\n" + third_party
        expected = (SOURCE + "\n" + security).replace(
            "http://us-east-1.ec2.archive.ubuntu.com/ubuntu/",
            "https://archive.ubuntu.com/ubuntu/") + "\n" + third_party
        self.assertEqual(rewrite(source), expected)
        self.assertEqual(rewrite(expected), expected)

    def test_unknown_or_unsafe_layout_unchanged(self):
        variants = [
            SOURCE.replace("noble noble-updates noble-backports", "jammy"),
            SOURCE.replace("us-east-1.ec2.archive.ubuntu.com", "us-east-2.ec2.archive.ubuntu.com"),
            SOURCE.replace("/usr/share/keyrings/ubuntu-archive-keyring.gpg", "/other/key.gpg"),
            SOURCE + "Trusted: yes\n",
            SOURCE + "Allow-Insecure: yes\n",
            SOURCE + "URIs: https://other.example/ubuntu\n",
            SOURCE.replace("/ubuntu/\n", "/ubuntu/ https://other.example/\n"),
            SOURCE.replace("Signed-By:", "Unknown:"),
        ]
        for source in variants:
            with self.subTest(source=source):
                self.assertEqual(rewrite(source), source)


if __name__ == "__main__":
    unittest.main()

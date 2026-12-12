import unittest

from bci_apt_mirror import rewrite, ubuntu_only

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

    def test_ubuntu_only_requires_complete_signed_noble_sources(self):
        complete = SOURCE + "\n" + SOURCE.replace(
            "noble noble-updates noble-backports", "noble-security")
        self.assertTrue(ubuntu_only(complete))
        self.assertTrue(ubuntu_only(rewrite(complete)))
        self.assertTrue(ubuntu_only(complete.replace(
            "http://us-east-1.ec2.archive.ubuntu.com/ubuntu/",
            "mirror+file:/etc/apt/apt-mirrors.txt")))
        for source in (
            SOURCE, "", complete.replace("noble-security", "jammy"),
            complete.replace("ubuntu-archive-keyring.gpg", "other.gpg"),
            complete.replace("Types: deb", "Types: deb deb-src"),
            complete + "Trusted: yes\n",
            complete + "URIs: https://example.invalid/ubuntu\n",
            complete.replace("http://us-east-1.ec2.archive.ubuntu.com/ubuntu/",
                             "https://packages.microsoft.com/ubuntu/24.04/prod"),
            complete.replace("Suites:", "Enabled: no\nSuites:"),
            complete.replace("Components: main", "Components: other"),
        ):
            with self.subTest(source=source):
                self.assertFalse(ubuntu_only(source))


if __name__ == "__main__":
    unittest.main()

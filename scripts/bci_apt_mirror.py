"""Narrow CI-only rewrite of the observed Ubuntu EC2 archive mirror.

Preserve every source field except a single known URI on signed Noble stanzas.
Do not touch third-party sources, multi-URI stanzas, or unfamiliar layouts.
"""
import re
import sys
from pathlib import Path

MIRROR = re.compile(r"(?m)^URIs: http://us-east-1\.ec2\.archive\.ubuntu\.com/ubuntu/?$")
SIGNED = "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg"
ALLOWED = {"noble", "noble-updates", "noble-security", "noble-backports"}


def rewrite(source):
    parts = re.split(r"(\n[ \t]*\n)", source)
    for i in range(0, len(parts), 2):
        block = parts[i]
        if len(MIRROR.findall(block)) != 1:
            continue
        lines = block.splitlines()
        suites = [line.removeprefix("Suites: ").split() for line in lines
                  if line.startswith("Suites: ")]
        if (len(suites) != 1 or not suites[0] or not set(suites[0]) <= ALLOWED
                or [line for line in lines if line.lower().startswith("signed-by:")] != [SIGNED]
                or sum(line.lower().startswith("uris:") for line in lines) != 1
                or any(line.lower().startswith(("trusted:", "allow-insecure:",
                    "allow-weak:", "allow-downgrade-to-insecure:")) for line in lines)):
            continue
        parts[i] = MIRROR.sub("URIs: https://archive.ubuntu.com/ubuntu/", block)
    return "".join(parts)


def main():
    if len(sys.argv) != 3:
        raise SystemExit("Expected input and new output file")
    raw = Path(sys.argv[1]).read_bytes()
    if len(raw) > 65536:
        raise ValueError("Unexpected source size")
    updated = rewrite(raw.decode("utf-8")).encode("utf-8")
    with Path(sys.argv[2]).open("xb") as handle:
        handle.write(updated)


if __name__ == "__main__":
    main()

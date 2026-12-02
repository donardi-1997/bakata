#!/usr/bin/env python3
"""Read-only DNS A-record check for the one BQI hostname."""

import ipaddress
import socket
import sys


HOST = "qa.bakata.store"


def main() -> int:
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} EXPECTED_IPV4", file=sys.stderr)
        return 2
    try:
        expected = str(ipaddress.IPv4Address(sys.argv[1]))
    except ipaddress.AddressValueError:
        print("Expected a valid IPv4 address", file=sys.stderr)
        return 2
    try:
        _, aliases, addresses = socket.gethostbyname_ex(HOST)
    except OSError as exc:
        print(f"DNS lookup failed for {HOST}: {type(exc).__name__}", file=sys.stderr)
        return 1
    found = sorted({str(ipaddress.IPv4Address(address)) for address in addresses})
    if found != [expected]:
        print(f"DNS mismatch for {HOST}: expected only {expected}; found {found}", file=sys.stderr)
        return 1
    try:
        ipv6_answers = socket.getaddrinfo(HOST, None, socket.AF_INET6, socket.SOCK_STREAM)
    except socket.gaierror as exc:
        if exc.errno != socket.EAI_NONAME:
            print(f"IPv6 DNS lookup failed for {HOST}: {type(exc).__name__}", file=sys.stderr)
            return 1
        ipv6_answers = []
    if ipv6_answers:
        print(f"Unexpected IPv6 answers for {HOST}; remove only the QA AAAA record before continuing.", file=sys.stderr)
        return 1
    if aliases:
        print(f"Unexpected DNS aliases for {HOST}: {aliases}", file=sys.stderr)
        return 1
    print(f"{HOST} A record matches the dynamic QA address {expected}. No DNS was changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

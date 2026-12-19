#!/usr/bin/env python3
"""Attestor host provisioning plan for the verifier/observer one-shots (PA-7b).

Prints the exact, fixed command list by default (dry run). ``--apply`` runs it
only as root on POSIX. It creates OS users and empty directories only: it never
generates, copies or reads keys, registry, anchor, pins or passphrases. Those
are delivered separately by the owner (K2 ceremony) into the config directory
as root-owned read-only files. Idempotent: users are created only if missing and
``install -d`` re-applies owner and mode.

Layout (matches ``host_agent_attest_entry`` and the unit templates):

  /etc/bakata-attest                    root:root 0751
  /etc/bakata-attest/<svc>              root:root 0755  (config, root-owned)
  /etc/bakata-attest/<svc>/custody      bakata-<svc> 0700
  /var/lib/bakata/attest-inbox/<svc>    root:root 0755  (owner places inputs)
  /var/lib/bakata/attest-outbox/<svc>   bakata-<svc> 0700 (signed acts)
"""
import argparse
import os
import subprocess
import sys

SERVICES = ("verifier", "observer")
CONFIG = "/etc/bakata-attest"
INBOX = "/var/lib/bakata/attest-inbox"
OUTBOX = "/var/lib/bakata/attest-outbox"


def _dir(mode, owner, path):
    return ["install", "-d", "-m", mode, "-o", owner, "-g", owner, path]


def plan():
    """Return ``[(argv, only_if_missing_user_or_None), ...]`` in order."""
    steps = [(_dir("0751", "root", CONFIG), None),
             (_dir("0751", "root", "/var/lib/bakata"), None),
             (_dir("0751", "root", INBOX), None),
             (_dir("0751", "root", OUTBOX), None)]
    for service in SERVICES:
        user = "bakata-" + service
        steps.extend([
            (["useradd", "--system", "--no-create-home", "--shell",
              "/usr/sbin/nologin", "--user-group", user], user),
            (_dir("0755", "root", "%s/%s" % (CONFIG, service)), None),
            (_dir("0700", user, "%s/%s/custody" % (CONFIG, service)), None),
            (_dir("0755", "root", "%s/%s" % (INBOX, service)), None),
            (_dir("0700", user, "%s/%s" % (OUTBOX, service)), None),
        ])
    return steps


def apply(steps, run=subprocess.run, user_exists=None):
    if user_exists is None:
        def user_exists(name):
            return run(["id", name], capture_output=True).returncode == 0
    if os.name != "posix" or os.geteuid() != 0:
        raise SystemExit("refused: --apply requires root on POSIX")
    for argv, user in steps:
        if user is not None and user_exists(user):
            continue
        run(argv, check=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    steps = plan()
    if args.apply:
        apply(steps)
        return 0
    for command, _user in steps:
        print(" ".join(command))
    return 0


if __name__ == "__main__":
    sys.exit(main())

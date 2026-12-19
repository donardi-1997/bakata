#!/usr/bin/env python3
"""One-command A12 observe window on the sandbox (owner terminal, one passphrase).

Runs, in order and with every mark persisted to an evidence directory outside
Git: preflight (read-only) -> publish ``idle`` -> ``T_MASK`` (stop+mask SSM,
retire credentials, negative reads) -> arm ``.path`` then poller -> owner
signature at ``T_NB`` (interactive: ``owner_sign_host_approval.py``) ->
publication only after ``T_FLOW`` (>= ``T_MASK`` + 1171 s) -> wait for the
host to claim and receipt through the ``.path``-activated executor -> evidence
-> ``T_CLOSE`` (stop every unit, persist the mark) -> restore SSM. The restore
runs in a ``finally`` and is retried; SSM is never left masked by a failure.

It touches only the sandbox host and the sandbox bucket. It never runs the
install unit, never forges a second approver and does not write production.
The CloudTrail count (A12-6) is a separate read-only step after ``T_CLOSE``.
Evidence only: this runner records journals and S3 versions; the poller-cycle
count (>= 2), ready->claim <= 180 s and "1 claim / 1 receipt" are judged from
``poller-journal-preflow.txt``, ``executor-journal.txt`` and ``s3-versions.json``
after the run, never asserted here. ``T_MASK`` is marked before the stop (a
conservative CloudTrail start); the actual stop time is ``stopped_at`` in
``T_MASKED``.
"""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
HOST = "ubuntu@3.89.147.155"
INSTANCE = "sandbox"
FLOW_OFFSET = 1171            # seconds after T_MASK (reference of the plan)
SIGN_OFFSET = 1100            # window start: signature allowed from here
CLAIM_WAIT = 600
UNITS = ("bakata-host-agent-signal@{i}.path", "bakata-host-agent-poller@{i}.service",
         "bakata-host-agent-executor@{i}.service",
         "bakata-host-agent-stage@{i}.service",
         "bakata-host-agent-install@{i}.service",
         "bakata-host-agent-sts-broker.socket",
         "bakata-host-agent-sts-broker.service")

MASK = r"""
set -u
H=/var/lib/bakata/a12-held; install -d -m 0700 $H
C=/root/.aws/credentials
[ -e $C ] || { echo "cred-missing"; exit 0; }
for u in bakata-poller bakata-executor; do
  sudo -u $u test ! -r $C && echo "neg-read $u PASS" || echo "neg-read $u FAIL"
done
sha256sum $C > $H/credentials.sha256
echo "stopped_at=$(date -u +%FT%TZ)"
systemctl stop amazon-ssm-agent && systemctl mask amazon-ssm-agent
mv $C $H/credentials
echo "ssm active=$(systemctl is-active amazon-ssm-agent) enabled=$(systemctl is-enabled amazon-ssm-agent) cred_present=$([ -e $C ] && echo yes || echo no)"
"""
RESTORE = r"""
set -u
H=/var/lib/bakata/a12-held; C=/root/.aws/credentials
if [ -e $H/credentials ]; then
  if [ -e $C ]; then echo "cred-conflict"; else mv $H/credentials $C; fi
fi
# Verify BEFORE the agent starts: on start it rotates the file on its own.
if [ -f $H/credentials.sha256 ]; then (cd /; sha256sum -c $H/credentials.sha256 2>&1 | sed 's/^/sha /'); fi
systemctl unmask amazon-ssm-agent; systemctl start amazon-ssm-agent; sleep 3
echo "ssm active=$(systemctl is-active amazon-ssm-agent) enabled=$(systemctl is-enabled amazon-ssm-agent) cred_present=$([ -e $C ] && echo yes || echo no)"
"""
STOP = r"""
systemctl stop %(units)s 2>&1
for u in %(units)s; do echo "$u=$(systemctl is-active $u)"; done
true
"""

class Stop(RuntimeError):
    """A window criterion failed; the caller restores and reports."""


class Env:
    """Side effects (ssh, local processes, clock) so tests can replace them."""

    def __init__(self, evidence, target_file):
        self.evidence, self.target_file = Path(evidence), Path(target_file)
        self.key = Path.home() / ".ssh" / "LightsailDefaultKey-us-east-1.pem"

    def now(self):
        return dt.datetime.now(dt.timezone.utc)

    def sleep(self, seconds):
        time.sleep(seconds)

    def host(self, script, check=True):
        run = subprocess.run(
            ["ssh", "-i", str(self.key), "-o", "IdentitiesOnly=yes",
             "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", HOST,
             "sudo bash -s"], input=script.replace("\r", "").encode("utf-8"),
            capture_output=True, timeout=300, check=False)
        run.stdout = run.stdout.decode("utf-8", "replace")
        run.stderr = run.stderr.decode("utf-8", "replace")
        if check and run.returncode:
            raise Stop("host-command-failed rc=%d %s" % (
                run.returncode, run.stderr.strip()[:200]))
        return run.stdout

    def aws_credentials(self):
        """Fresh short-lived credentials from the CLI session, per call.

        The CLI refreshes its SSO session; the older boto3 here cannot, and a
        cached export would expire inside the window. Nothing is stored.
        """
        run = subprocess.run(["aws", "configure", "export-credentials",
                              "--format", "process"], capture_output=True,
                             text=True, check=False)
        try:
            row = json.loads(run.stdout)
            return {"AWS_ACCESS_KEY_ID": row["AccessKeyId"],
                    "AWS_SECRET_ACCESS_KEY": row["SecretAccessKey"],
                    "AWS_SESSION_TOKEN": row["SessionToken"]}
        except (ValueError, KeyError):
            raise Stop("aws-session-unusable") from None

    def local(self, argv, *, interactive=False, check=True):
        env = dict(os.environ, BAKATA_HOST_AGENT_SANDBOX_TARGET=str(self.target_file))
        env.update(self.aws_credentials())
        for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
            env.pop(name, None)
        run = subprocess.run(argv, cwd=ROOT, env=env, text=True, check=False,
                             capture_output=not interactive)
        if check and run.returncode:
            raise Stop("local-command-failed rc=%d %s" % (
                run.returncode, (run.stderr or "")[:200]))
        return (run.stdout or "") if not interactive else ""


def _json_lines(text):
    for line in text.splitlines():
        start = line.find("{")
        if start < 0:
            continue
        try:
            row = json.loads(line[start:])
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


def executor_outcome(journal):
    """Last structured executor outcome (state/reason/executed/receipt)."""
    rows = [r for r in _json_lines(journal) if "state" in r]
    if not rows:
        return {"state": None, "reason": "no-structured-outcome"}
    row = rows[-1]
    return {"state": row.get("state"), "reason": row.get("reason"),
            "executed": row.get("executed"),
            "receipt": bool(row.get("receipt")),
            "sequence": row.get("sequence")}


def poller_outcomes(journal):
    return [{"state": r.get("state"), "sequence": r.get("sequence"),
             "signaled": r.get("signaled"), "rearmed": r.get("rearmed")}
            for r in _json_lines(journal) if "signaled" in r]


class Window:
    def __init__(self, env):
        self.env, self.marks = env, {}
        self.log = env.evidence / "marks.jsonl"

    def mark(self, name, value=None):
        stamp = self.env.now().isoformat()
        self.marks[name] = stamp
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"mark": name, "at": stamp, "value": value},
                                    sort_keys=True) + "\n")
        print("%s %s %s" % (stamp, name, value if value is not None else ""))
        return stamp

    def wait_until(self, moment):
        while True:
            remaining = (moment - self.env.now()).total_seconds()
            if remaining <= 0:
                return
            if int(remaining) % 120 < 15:
                print("%s waiting, %d s to go" % (self.env.now().isoformat(), remaining))
            self.env.sleep(min(remaining, 15))

    def preflight(self):
        account = self.env.local([
            sys.executable, "-c",
            "import boto3;print(boto3.client('sts').get_caller_identity()"
            "['Account'])"]).strip()
        if account != "765761474007":
            raise Stop("aws-session-unusable")
        out = self.env.host(
            "chronyc tracking | grep 'System time'; "
            "echo ssm=$(systemctl is-active amazon-ssm-agent); "
            "for u in %s; do echo $u=$(systemctl is-active $u); done; "
            "ls /etc/bakata/host-agent/owner-trust.json "
            "/etc/bakata/host-agent/owner-anchor.json "
            "/usr/local/lib/bakata/control-runtime-package-v1.json "
            "/var/lib/bakata/status/host-evidence.json >/dev/null && echo files=ok"
            % " ".join(u.format(i=INSTANCE) for u in UNITS))
        match = re.search(r"System time\s*:\s*([0-9.]+) seconds", out)
        if not match or float(match.group(1)) > 5:
            raise Stop("clock-offset")
        if "ssm=active" not in out or "files=ok" not in out:
            raise Stop("preflight-state")
        # The poller and the STS broker may be left running from the earlier
        # A12-3 work; T_ARM restarts them under the installed package. Anything
        # that executes (executor, stage, install, .path) must be quiescent.
        quiet = ("signal@", "executor@", "stage@", "install@")
        if any(line.endswith("=active") and any(q in line for q in quiet)
               for line in out.splitlines()):
            raise Stop("units-already-active")
        self.mark("PREFLIGHT", {"chrony_offset_s": float(match.group(1))})

    def run(self, *, sign):
        env = self.env
        try:
            self.preflight()
            env.local([sys.executable, "scripts/a12_observe_prepare.py", "idle",
                       "--sequence", str(args_state.get("base_sequence", 1)),
                       "--confirm", "bakata-sbx-c8-storage"])
            self.mark("IDLE_PUBLISHED",
                      {"sequence": args_state.get("base_sequence", 1)})
            t_mask = dt.datetime.fromisoformat(self.mark("T_MASK", "begin"))
            masked = env.host(MASK).strip()
            self.mark("T_MASKED", masked)
            if ("inactive" not in masked or "enabled=masked" not in masked
                    or "FAIL" in masked or "cred_present=no" not in masked
                    or masked.count("PASS") != 2):
                raise Stop("mask-criteria-failed")
            self.mark("T_ARM", env.host(
                "systemctl stop bakata-host-agent-poller@%s.service "
                "bakata-host-agent-sts-broker.service "
                "bakata-host-agent-sts-broker.socket; "
                "systemctl start bakata-host-agent-sts-broker.socket; "
                "systemctl start bakata-host-agent-signal@%s.path; "
                "systemctl is-active bakata-host-agent-signal@%s.path"
                % (INSTANCE, INSTANCE, INSTANCE)).strip())
            polled = env.host(
                "systemctl start bakata-host-agent-poller@%s.service; sleep 3; "
                "systemctl is-active bakata-host-agent-poller@%s.service; true"
                % (INSTANCE, INSTANCE)).strip()
            self.mark("T_POLL", polled)
            if polled.splitlines()[-1:] != ["active"]:
                (env.evidence / "poller-start-failure.txt").write_text(env.host(
                    "journalctl -u bakata-host-agent-poller@%s.service --no-pager "
                    "-o short-iso | tail -n 60" % INSTANCE, check=False),
                    encoding="utf-8")
                raise Stop("poller-did-not-start")
            not_before = t_mask + dt.timedelta(seconds=SIGN_OFFSET)
            request = env.evidence / "request.json"
            env.local([sys.executable, "scripts/a12_observe_prepare.py", "request",
                       "--registry", str(env.evidence / "owner-keys.json"),
                       "--not-before", not_before.isoformat(),
                       "--sequence", str(args_state.get("base_sequence", 1) + 1),
                       "--output", str(request)])
            self.wait_until(not_before)
            print("\a=== ACTION REQUIRED NOW: confirm and sign within %d minutes ===" % 14)
            signed = env.evidence / "signed-approval.json"
            sign(request, signed)
            self.mark("SIGNED", {"file": signed.name})
            self.wait_until(t_mask + dt.timedelta(seconds=FLOW_OFFSET))
            (env.evidence / "poller-journal-preflow.txt").write_text(env.host(
                "journalctl -u bakata-host-agent-poller@%s.service --no-pager "
                "-o short-iso | tail -n 200" % INSTANCE, check=False),
                encoding="utf-8")
            bundle = env.evidence / "bundle.json"
            env.local([sys.executable, "scripts/a12_observe_prepare.py", "bundle",
                       "--request", str(request), "--signed", str(signed),
                       "--output", str(bundle)])
            self.mark("T_FLOW", {"seconds_after_mask": FLOW_OFFSET})
            receipt = env.evidence / "dispatch-receipt.json"
            env.local([sys.executable, "scripts/bakata_ops_pull_entry.py",
                       "--observe-profile", "host-health", "--bundle", str(bundle),
                       "--dispatch", "true", "--dispatch-enabled", "true",
                       "--output", str(receipt)], check=False)
            state = json.loads(receipt.read_text(encoding="utf-8")).get("state")
            self.mark("DISPATCH", {"state": state})
            if state != "dispatched":
                raise Stop("dispatch-" + str(state))
            self.await_host()
        finally:
            self.close_and_restore()

    def await_host(self):
        env = self.env
        since = self.marks["T_FLOW"]
        deadline = env.now() + dt.timedelta(seconds=CLAIM_WAIT)
        journal = ""
        done = False
        while env.now() < deadline:
            journal = env.host(
                "journalctl -u bakata-host-agent-executor@%s.service "
                "--since '%s' --no-pager -o short-iso | tail -n 80"
                % (INSTANCE, since.replace("+00:00", "Z")), check=False)
            if "Deactivated successfully" in journal or "Failed with result" in journal:
                done = True
                break
            env.sleep(10)
        (env.evidence / "executor-journal.txt").write_text(journal, encoding="utf-8")
        outcome = executor_outcome(journal)
        self.mark("T_OBS", {"executor_finished_after_flow": done,
                            "journal_lines": len(journal.splitlines()),
                            "outcome": outcome})
        versions = env.local(
            ["aws", "s3api", "list-object-versions", "--bucket",
             "bakata-sbx-c8-storage", "--prefix",
             "observability/host-agent/bakata-sbx-c8-sandbox/", "--query",
             "Versions[].[Key,VersionId,LastModified,Size]", "--output", "json"])
        (env.evidence / "s3-versions.json").write_text(versions, encoding="utf-8")
        if not done or outcome.get("state") != "succeeded":
            # No point holding the window open for a second cycle.
            raise Stop("executor-outcome-%s-%s" % (
                outcome.get("state"), outcome.get("reason")))
        env.sleep(180)
        poller = env.host("journalctl -u bakata-host-agent-poller@%s.service "
                          "--no-pager -o short-iso | tail -n 200" % INSTANCE,
                          check=False)
        (env.evidence / "poller-journal.txt").write_text(poller, encoding="utf-8")
        self.mark("T_SECOND", {"poller_tail": poller_outcomes(poller)[-3:]})

    def close_and_restore(self):
        env = self.env
        units = " ".join(u.format(i=INSTANCE) for u in UNITS)
        closed = False
        for _ in range(3):
            try:
                out = env.host(STOP % {"units": units})
                states = [line.split("=", 1)[1] for line in out.splitlines()
                          if re.match(r"^bakata-host-agent-\S+=", line)]
                if states and all(state != "active" for state in states):
                    closed = True
                    break
            except BaseException:  # noqa: BLE001 - never abandon the restore
                pass
            env.sleep(5)
        self.mark("T_CLOSE" if closed else "CLOSE_UNVERIFIED",
                  "units inactive" if closed else "manual check required")
        for _ in range(3):
            try:
                out = env.host(RESTORE).strip()
            except BaseException as exc:  # noqa: BLE001
                self.mark("RESTORE_RETRY", str(exc)[:120])
                env.sleep(10)
                continue
            healthy = ("active=active" in out and "enabled=enabled" in out
                       and "cred_present=yes" in out
                       and "cred-conflict" not in out and "FAILED" not in out
                       and ("sha /root/.aws/credentials: OK" in out
                            or "sha " not in out))
            if healthy:
                self.mark("T_RESTORE", out)
                return
            self.mark("RESTORE_RETRY", out[:160])
            env.sleep(10)
        self.mark("RESTORE_FAILED", "manual intervention required")

def interactive_sign(env):
    def sign(request, signed):
        env.local([sys.executable, "scripts/owner_sign_host_approval.py",
                   "--custody", args_state["custody"], "--public", args_state["public"],
                   "--registry", str(env.evidence / "owner-keys.json"),
                   "--target", "sandbox", "--trust", str(env.evidence / "owner-trust.json"),
                   "--anchor", str(env.evidence / "anchor.json"),
                   "--previous-anchor", str(env.evidence / "anchor-previous.json"),
                   "--request", str(request), "--output", str(signed)],
                  interactive=True)
    return sign


args_state = {}


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--custody", required=True)
    parser.add_argument("--public", required=True)
    parser.add_argument("--evidence", type=Path, required=True,
                        help="new directory outside Git; must not exist")
    parser.add_argument("--owner-keys", type=Path, required=True)
    parser.add_argument("--trust", type=Path, required=True)
    parser.add_argument("--anchor", type=Path, required=True)
    parser.add_argument("--previous-anchor", type=Path, required=True)
    parser.add_argument("--target-file", type=Path, required=True)
    parser.add_argument("--base-sequence", type=int, default=1,
                        help="idle sequence; observe uses base+1; must be strictly newer than the live slot")
    args = parser.parse_args(argv)
    args.evidence.mkdir(parents=True)
    for name, source in (("owner-keys.json", args.owner_keys),
                         ("owner-trust.json", args.trust),
                         ("anchor.json", args.anchor),
                         ("anchor-previous.json", args.previous_anchor)):
        (args.evidence / name).write_bytes(source.read_bytes())
    args_state.update(custody=args.custody, public=args.public,
                       base_sequence=args.base_sequence)
    env = Env(args.evidence, args.target_file)
    window = Window(env)
    try:
        window.run(sign=interactive_sign(env))
    except Stop as exc:
        window.mark("STOP", str(exc))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

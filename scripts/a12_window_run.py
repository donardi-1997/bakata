#!/usr/bin/env python3
"""One-command A12 observe window on the sandbox (owner terminal, one passphrase).

Runs, in order and with every mark persisted to an evidence directory outside
Git: preflight (read-only, including CloudTrail selectors) -> publish ``idle``
-> start A12-6 sampling and restart SSM for the positive control -> ``T_STOP``
(stop+mask SSM, retire credentials, negative reads) -> confirmed ``T_MASK``
-> arm ``.path`` then poller -> owner
signature at ``T_NB`` (interactive: ``owner_sign_host_approval.py``) ->
publication only after ``T_FLOW`` (>= ``T_MASK`` + 1171 s) -> wait for the
host to claim and receipt through the ``.path``-activated executor -> evidence
-> ``T_CLOSE`` (stop every unit, persist the mark) -> restore SSM. The restore
runs in a ``finally`` and is retried; SSM is never left masked by a failure.

It touches only the sandbox host and the sandbox bucket. It never forges a
second approver and does not write production. The install unit runs ONLY in
the opt-in stage->install segment (``--install-segment-config``: observe,
stage, install; no observe after STAGE because it would advance the slot and
the dispatcher requires the staged candidate to be current). That segment
signs the install approval and both sandbox grant rows interactively.
After verified SSM restore, sampling continues until the fixed ``T_COUNT``
and the unchanged CloudTrail collector records its ``A12_6`` verdict.
Evidence only: this runner records journals and S3 versions; the poller-cycle
count (>= 2), ready->claim <= 180 s and "1 claim / 1 receipt" are judged from
``poller-journal-preflow.txt``, ``executor-journal.txt`` and ``s3-versions.json``
after the run, never asserted here. The host's stop initiation time is
``stopped_at`` in ``T_MASKED``; ``T_MASK`` requires a verified stop and mask.
"""
import argparse
import configparser
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import a12_agent_state as a12

ROOT = Path(__file__).resolve().parents[1]
HOST = "ubuntu@3.89.147.155"
INSTANCE = "sandbox"
FLOW_OFFSET = 1171            # seconds after T_MASK (reference of the plan)
SIGN_OFFSET = 1100            # window start: signature allowed from here
CLAIM_WAIT = 600
INSTALL_WAIT = 2700  # the install unit is oneshot with TimeoutStartSec=40min
INSTALL_PROMPT_MARGIN = 120  # never open an interactive prompt this close to claim_before
# The role-token event is requested by the agent's periodic credential refresh
# (measured 30 min on 2026-12-20, obs14); a restart with cached credentials emits
# none. The pre window must cross that cycle by a bounded margin.
MIN_LEAD_SECONDS = 1860
LEAD_SECONDS = 1920
POST_SECONDS = 2100  # > 30 min + delivery margin: role-token recurs every 30 min
QUIET_SECONDS = 10   # collector needs last agent log <= T_MASK; obs14 margin was 3.1 s
ANCHOR_MARGIN = 1800  # owner anchor must outlive preflight + flow + margin
CONTROL_TIMEOUT = 90  # measured from the restart command returning
LOCAL_TIMEOUT = 600
COLLECTOR_TIMEOUT = 3000  # the collector itself waits up to 4 x 300 s between exports
DELIVERY_WAIT = 2400         # covers the next 30-min role-token refresh after T_COUNT
DELIVERY_GRACE = 300          # additional fixed wait after sampling, never moves T_COUNT
STAGE_INPUTS = {"plan": "--plan", "fixture": "--fixture",
                "auxiliary": "--auxiliary", "staging_pins": "--pins",
                "migration_policy": "--migration-policy",
                "executor_package": "--executor-package"}
INSTALL_INPUTS = ("latch", "install_pins", "intake_version_id", "verifier_custody")
INSTALL_GRANT_ROLES = ("owner", "verifier")
OBSERVE_PREPARE = "scripts/a12_observe_prepare.py"
INSTALL_REQUEST = "scripts/a12_install_request.py"
INSTALL_GRANT_PREPARE = "scripts/sandbox_grant_prepare.py"
INSTALL_GRANT_SIGN = "scripts/owner_sign_approval.py"
INSTALL_PREPARE = "scripts/a12_install_prepare.py"
STAGE_PREPARE = "scripts/a12_stage_prepare.py"
STAGE_UNIT = f"bakata-host-agent-stage@{INSTANCE}.service"
INSTALL_UNIT = f"bakata-host-agent-install@{INSTANCE}.service"
EXECUTOR_UNIT = f"bakata-host-agent-executor@{INSTANCE}.service"
SIGNAL_UNIT = f"bakata-host-agent-signal@{INSTANCE}.path"
POLLER_UNIT = f"bakata-host-agent-poller@{INSTANCE}.service"
UNITS = ("bakata-host-agent-signal@{i}.path", "bakata-host-agent-poller@{i}.service",
         "bakata-host-agent-executor@{i}.service",
         "bakata-host-agent-stage@{i}.service",
         "bakata-host-agent-install@{i}.service",
         "bakata-host-agent-sts-broker.socket",
         "bakata-host-agent-sts-broker.service")

# Closed journal contract: host_agent_runtime's guard contention and pending
# operation/approval/receipt reads, plus host_agent_stage's prepare-unavailable
# reasons. The same reason on a row with a receipt is not a pending result.
STAGE_RETRYABLE = {
    "busy": frozenset(("guard-busy",)),
    "blocked": frozenset((
        "operation-not-yet-valid", "clock-not-synchronized", "approval-unavailable",
        "receipt-unreadable", "artifact-unavailable", "stage-timeout", "disk-space-insufficient",
        "migration-policy-custody", "executor-package-custody",
        "predecessor-unverified", "releases-root-unverified")),
}

MASK = r"""
set -u
H=/var/lib/bakata/a12-held; install -d -m 0700 $H
C=/root/.aws/credentials
[ -e $H/credentials ] && { echo "held-exists"; exit 0; }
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

def _stamp(text):
    """Parse an SSO cache timestamp, including the UTC/Z suffix."""
    text = str(text)
    for suffix in ("UTC", "Z"):
        if text.endswith(suffix):
            return dt.datetime.fromisoformat(text[:-len(suffix)] + "+00:00")
    return dt.datetime.fromisoformat(text)


def sso_session_info(home=None, profile=None):
    """Expiry and refresh data of the profile's SSO token, when it uses SSO.

    Reads only startUrl/expiresAt/registrationExpiresAt and whether a refresh
    token and client id exist; the token values themselves are never copied.
    A short-lived access token is normal: the CLI refreshes it while the
    registration and refresh token are valid.
    """
    home = Path(home) if home is not None else Path.home()
    profile = profile or os.environ.get("AWS_PROFILE", "default")
    parser = configparser.RawConfigParser()
    try:
        parser.read(home / ".aws" / "config", encoding="utf-8")
    except OSError:
        return None
    section = next((parser[name] for name in ("profile " + profile, profile)
                    if parser.has_section(name)), None)
    if section is None:
        return None
    start = section.get("sso_start_url")
    named = section.get("sso_session")
    if named and parser.has_section("sso-session " + named):
        session = parser["sso-session " + named]
        start = session.get("sso_start_url") or start
    if not start:
        return None
    best = None
    for token in (home / ".aws" / "sso" / "cache").glob("*.json"):
        try:
            row = json.loads(token.read_text(encoding="utf-8"))
            if row.get("startUrl") != start:
                continue
            expiry = _stamp(row["expiresAt"])
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=dt.timezone.utc)
            registration = None
            if row.get("registrationExpiresAt"):
                registration = _stamp(row["registrationExpiresAt"])
                if registration.tzinfo is None:
                    registration = registration.replace(tzinfo=dt.timezone.utc)
            candidate = {"expires_at": expiry,
                         "registration_expires_at": registration,
                         "refreshable": bool(row.get("refreshToken")
                                             and row.get("clientId"))}
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if best is None or candidate["expires_at"] > best["expires_at"]:
            best = candidate
    return best


class Stop(RuntimeError):
    """A window criterion failed; the caller restores and reports."""

    def __init__(self, message, exit_code=2):
        super().__init__(message)
        self.exit_code = exit_code


class Env:
    """Side effects (ssh, local processes, clock) so tests can replace them."""

    def __init__(self, evidence, target_file):
        self.evidence, self.target_file = Path(evidence), Path(target_file)
        self.key = Path.home() / ".ssh" / "LightsailDefaultKey-us-east-1.pem"

    def now(self):
        return dt.datetime.now(dt.timezone.utc)

    def sleep(self, seconds):
        time.sleep(seconds)

    def _host_result(self, script, *, timeout, check):
        run = subprocess.run(
            ["ssh", "-i", str(self.key), "-o", "IdentitiesOnly=yes",
             "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", HOST,
             "sudo bash -s"], input=script.replace("\r", "").encode("utf-8"),
             capture_output=True, timeout=timeout, check=False)
        if check and run.returncode:
            raise Stop("host-command-failed rc=%d %s" % (
                run.returncode, run.stderr.decode("utf-8", "replace").strip()[:200]))
        return run

    def host(self, script, check=True, *, timeout=300):
        return self._host_result(script, timeout=timeout, check=check).stdout.decode(
            "utf-8", "replace")

    def host_retry(self, script, *, timeout=300):
        """Host command for idempotent starts: one retry on transport failure only."""
        for attempt in (1, 2):
            try:
                result = self._host_result(script, timeout=timeout, check=False)
            except subprocess.TimeoutExpired:
                if attempt == 2:
                    raise Stop("host-command-timeout") from None
                continue
            if result.returncode == 255 and attempt == 1:
                continue
            if result.returncode:
                raise Stop("host-command-failed rc=%d %s" % (
                    result.returncode,
                    result.stderr.decode("utf-8", "replace").strip()[:200]))
            return result.stdout.decode("utf-8", "replace")

    def host_bytes(self, script, *, timeout):
        try:
            result = self._host_result(script, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            raise a12.HostProbeTransport("ssh-timeout") from None
        if result.returncode == 255:
            raise a12.HostProbeTransport("ssh-exit-255")
        if result.returncode:
            raise Stop("host-probe-command-failed")
        return result.stdout

    def aws_credentials(self, *, timeout=None):
        """Fresh short-lived credentials from the CLI session, per call.

        The CLI refreshes its SSO session; the older boto3 here cannot, and a
        cached export would expire inside the window. Nothing is stored.
        """
        row = self.aws_export(timeout=timeout)
        return {"AWS_ACCESS_KEY_ID": row["AccessKeyId"],
                "AWS_SECRET_ACCESS_KEY": row["SecretAccessKey"],
                "AWS_SESSION_TOKEN": row["SessionToken"]}

    def aws_export(self, *, timeout=None):
        run = subprocess.run(["aws", "configure", "export-credentials",
                              "--format", "process"], capture_output=True,
                             text=True, check=False, timeout=timeout)
        try:
            return json.loads(run.stdout)
        except ValueError:
            raise Stop("aws-session-unusable") from None

    def aws_credential_expiry(self):
        """The CLI session expiry when reported; never stored or exported."""
        stamp = self.aws_export(timeout=60).get("Expiration")
        try:
            return dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")) if stamp else None
        except (AttributeError, ValueError):
            return None

    def sso_session_info(self):
        return sso_session_info()

    def describe_node(self, node):
        import boto3
        from botocore.config import Config

        credentials = self.aws_credentials(timeout=10)
        client = boto3.client("ssm", region_name=a12.REGION,
                              aws_access_key_id=credentials["AWS_ACCESS_KEY_ID"],
                              aws_secret_access_key=credentials["AWS_SECRET_ACCESS_KEY"],
                              aws_session_token=credentials["AWS_SESSION_TOKEN"],
                              config=Config(connect_timeout=5, read_timeout=5,
                                            retries={"total_max_attempts": 1}))
        try:
            return client.describe_instance_information(InstanceInformationFilterList=[
                {"key": "InstanceIds", "valueSet": [node]}])
        finally:
            close = getattr(client, "close", None)
            if close is not None:
                close()

    def _local_env(self):
        env = dict(os.environ, BAKATA_HOST_AGENT_SANDBOX_TARGET=str(self.target_file))
        env.update(self.aws_credentials(timeout=60))
        for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
            env.pop(name, None)
        return env

    def local_result(self, argv, timeout=LOCAL_TIMEOUT):
        try:
            return subprocess.run(argv, cwd=ROOT, env=self._local_env(), check=False,
                                  capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            # A hung local call must fail the evidence, never block the run.
            return subprocess.CompletedProcess(argv, 124, b"", b"timeout")

    def local(self, argv, *, interactive=False, check=True):
        run = subprocess.run(argv, cwd=ROOT, env=self._local_env(), text=True, check=False,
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


def trail_delivery_time(raw):
    try:
        value = json.loads(raw).get("LatestDeliveryTime")
        return None if not value else dt.datetime.fromisoformat(
            str(value).replace("Z", "+00:00")).astimezone(dt.timezone.utc)
    except (ValueError, AttributeError, TypeError):
        return None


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


def stage_inputs(path):
    row = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(row, dict) or row.keys() != STAGE_INPUTS.keys()
            or any(not isinstance(value, str) or not value.strip() for value in row.values())):
        raise ValueError("expected six non-empty stage input paths")
    return {name: str(path.absolute().parent / row[name]) for name in STAGE_INPUTS}


def stage_identity(registry, not_before, sequence):
    # Import only for the opt-in segment. "authorization" is the existing
    # wire label in the unsigned owner act, not an approval or a target.
    from a12_observe_prepare import WINDOW, derive_owner_sub, hp

    stamp = not_before.isoformat()
    seed = hashlib.sha256(f"a12-stage|{stamp}|{sequence}".encode())
    return {"operation_id": seed.hexdigest(),
            "nonce": hashlib.sha256(seed.digest()).hexdigest(),
            "host_epoch": 1, "sequence": sequence,
            "owner_sub": derive_owner_sub(registry.read_bytes()),
            "authorization": hp.center.PROD_AUTHORIZATION,
            "not_before": stamp, "approved_at": stamp,
            "claim_before": (not_before + WINDOW).isoformat()}


def install_inputs(path):
    row = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(row, dict) or row.keys() != set(INSTALL_INPUTS)
            or any(not isinstance(value, str) or not value.strip() for value in row.values())):
        raise ValueError("expected four non-empty install inputs")
    base = path.absolute().parent
    for name in ("latch", "install_pins"):
        if not (base / row[name]).is_file():
            raise ValueError(f"{name} is not a file")
    return {"latch": str(base / row["latch"]),
            "install_pins": str(base / row["install_pins"]),
            "intake_version_id": row["intake_version_id"],
            # The verifier key lives in its own custody root (separate identity).
            "verifier_custody": str(base / row["verifier_custody"])}


def install_identity(registry, not_before, sequence):
    """Install identity: the stage identity shape under its own operation id."""
    row = stage_identity(registry, not_before, sequence)
    seed = hashlib.sha256(f"a12-install|{not_before.isoformat()}|{sequence}".encode())
    row["operation_id"] = seed.hexdigest()
    row["nonce"] = hashlib.sha256(seed.digest()).hexdigest()
    for name in ("approved_at", "claim_before"):
        row.pop(name)
    return row


def window_remaining(operation, now):
    """Seconds left before the dispatcher rejects a publication of this operation."""
    return (dt.datetime.fromisoformat(operation["claim_before"]) - now).total_seconds()


def poller_outcomes(journal):
    return [{"state": r.get("state"), "sequence": r.get("sequence"),
             "signaled": r.get("signaled"), "rearmed": r.get("rearmed")}
            for r in _json_lines(journal) if "signaled" in r]


class Window:
    def __init__(self, env, *, node=a12.NODE, lead_seconds=LEAD_SECONDS,
                 post_seconds=POST_SECONDS, sampler_factory=a12.Sampler,
                 stage_config=None, install_config=None):
        self.install_config = install_config
        self.env, self.marks = env, {}
        self.log = env.evidence / "marks.jsonl"
        self.scope = a12.build_scope(node)
        self.lead_seconds, self.post_seconds = lead_seconds, post_seconds
        self.sampler_factory = sampler_factory
        self.stage_config = stage_config

    def mark(self, name, value=None, *, at=None):
        stamp = (at if at is not None else self.env.now()).isoformat()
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

    @staticmethod
    def anchor_deadline():
        """Owner anchor expiry (anchored_at + max_anchor_age) when its files are known."""
        anchor_path, trust_path = args_state.get("anchor"), args_state.get("trust")
        if not anchor_path or not trust_path:
            return None
        try:
            anchored = int(json.loads(
                Path(anchor_path).read_text(encoding="utf-8"))["anchored_at"])
            max_age = int(json.loads(
                Path(trust_path).read_text(encoding="utf-8"))["max_anchor_age"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return (dt.datetime.fromtimestamp(anchored, dt.timezone.utc)
                + dt.timedelta(seconds=max_age))

    def preflight(self):
        account = self.env.local([
            sys.executable, "-c",
            "import boto3;print(boto3.client('sts').get_caller_identity()"
            "['Account'])"]).strip()
        if account != a12.ACCOUNT:
            raise Stop("aws-session-unusable")
        now = self.env.now()
        sso = self.env.sso_session_info()
        if sso is not None:
            # A short-lived access token is normal: the CLI refreshes it. Only
            # an expiring registration or a token that cannot refresh blocks.
            if (sso["registration_expires_at"] is not None
                    and sso["registration_expires_at"] <= now + dt.timedelta(hours=2)):
                raise Stop("aws-session-expiring")
            if not sso["refreshable"] and sso["expires_at"] <= now + dt.timedelta(hours=2):
                raise Stop("aws-session-expiring")
        else:
            expiry = self.env.aws_credential_expiry()
            if expiry is not None and expiry <= now + dt.timedelta(minutes=45):
                raise Stop("aws-session-expiring")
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
        deadline = self.anchor_deadline()
        if deadline is not None and deadline <= (
                self.env.now() + dt.timedelta(
                    seconds=self.lead_seconds + FLOW_OFFSET + ANCHOR_MARGIN)):
            raise Stop("anchor-expiry-margin")
        sign_at = self.env.now() + dt.timedelta(seconds=self.lead_seconds + SIGN_OFFSET)
        self.mark("PREFLIGHT", {
            "chrony_offset_s": float(match.group(1)),
            "sign_at_utc": sign_at.replace(microsecond=0).isoformat(),
            "sign_at_local": sign_at.astimezone().isoformat(timespec="seconds"),
            "sso_expiry": None if sso is None else sso["expires_at"].isoformat(),
            "sso_refreshable": None if sso is None else sso["refreshable"],
            "anchor_deadline": None if deadline is None else deadline.isoformat()})
        result = self.env.local_result([sys.executable, str(a12.COLLECTOR), "await-selectors",
                                        "--account", a12.ACCOUNT, "--region", a12.REGION,
                                        "--trail-name", a12.TRAIL, "--timeout-s", "1800"],
                                       timeout=1810)
        (self.env.evidence / "cloudtrail-selectors.json").write_bytes(result.stdout)
        if result.returncode or a12.collector_verdict(result).get("verdict") != "PASS":
            raise Stop("cloudtrail-selectors-unverified")

    def open_control(self, sampler):
        env = self.env
        # CloudTrail stamps events to the whole second, so an event inside the
        # opening second would fall before a fractional T_OPEN. Floor it: the
        # pre-mask control window then contains the whole opening second.
        opened = dt.datetime.fromisoformat(
            self.mark("T_OPEN", at=env.now().replace(microsecond=0)))
        first = sampler.sample()
        if first is None or not a12.running(first):
            raise Stop("control-initial-sample-not-running")
        self.mark("T_CONTROL_RESTART")
        try:
            env.host("timeout 25s systemctl restart amazon-ssm-agent\n", timeout=30)
            deadline = env.now() + dt.timedelta(seconds=CONTROL_TIMEOUT)
            while env.now() < deadline:
                begun = env.now()
                ready = sampler.sample(running_after=first["service"]["last_ping"])
                if ready is not None and env.now() <= deadline:
                    sampler.start(first_at=begun)
                    self.wait_until(opened + dt.timedelta(seconds=self.lead_seconds))
                    return
                env.sleep(2)
            raise Stop("control-restart-readiness-timeout")
        except BaseException:
            # Nothing is masked yet, but the restart may have left SSM stopped:
            # best-effort start (retried), recorded, then the original error.
            self.recover_ssm_before_mask()
            raise

    def recover_ssm_before_mask(self):
        outcome = "unverified"
        for _ in range(3):
            try:
                out = self.env.host(
                    "systemctl unmask amazon-ssm-agent; systemctl start amazon-ssm-agent; "
                    "sleep 2; echo ssm=$(systemctl is-active amazon-ssm-agent) "
                    "$(systemctl is-enabled amazon-ssm-agent)\n", timeout=60)
                if "ssm=active enabled" in out:
                    outcome = "ssm active/enabled"
                    break
            except BaseException:  # noqa: BLE001 - keep trying, never mask the cause
                self.env.sleep(2)
        self.mark("CONTROL_RECOVERY", outcome)

    def collect_a12(self, sampler):
        env = self.env
        if not {"T_CLOSE", "T_RESTORE", "T_RESTORE_VERIFIED"} <= self.marks.keys():
            raise Stop("close-or-restore-unverified")
        opened, stopped, mask, close, restored, healthy = (
            dt.datetime.fromisoformat(self.marks[key])
            for key in ("T_OPEN", "T_STOP", "T_MASK", "T_CLOSE", "T_RESTORE",
                        "T_RESTORE_VERIFIED"))
        counted = max(close + dt.timedelta(seconds=960),
                      healthy + dt.timedelta(seconds=self.post_seconds))
        sampler.set_count(counted)
        self.wait_until(counted)
        self.mark("T_COUNT", at=counted)
        sampler.stop()
        for name, document in (
            ("scope", self.scope),
            ("instrument", a12.build_instrument(t_open=opened, t_stop=stopped,
                                                t_restore=restored, t_count=counted)),
        ):
            (env.evidence / f"{name}.json").write_bytes(a12.json_bytes(document))
        try:
            agent_state = sampler.finish(opened, counted,
                                         boundaries=(stopped, mask, close, restored))
        except ValueError as exc:
            raise Stop(f"a12-sampler: {exc}") from None
        (env.evidence / "agent-state.json").write_bytes(a12.json_bytes(agent_state))
        # Give the trail a fixed chance to deliver past T_COUNT. The collector
        # still checks delivery itself; no retry or timestamp adjustment.
        self.wait_until(counted + dt.timedelta(seconds=DELIVERY_GRACE))
        # CloudTrail only delivers when events exist, and the collector needs a
        # delivery at or after T_COUNT. Poll (never moving T_COUNT) until the
        # trail has delivered past it or the bounded wait ends; the collector
        # then decides, so a silent trail still FAILs honestly.
        give_up = counted + dt.timedelta(seconds=DELIVERY_GRACE + DELIVERY_WAIT)
        polls = []
        while True:
            status = env.local_result(["aws", "cloudtrail", "get-trail-status",
                                       "--name", a12.TRAIL, "--region", a12.REGION,
                                       "--output", "json", "--no-cli-pager"])
            (env.evidence / "cloudtrail-trail-status.json").write_bytes(status.stdout)
            if status.returncode:
                raise Stop("cloudtrail-trail-status-failed")
            delivered = trail_delivery_time(status.stdout)
            polls.append({"at": env.now().isoformat(),
                          "latest_delivery": None if delivered is None else delivered.isoformat()})
            if (delivered is not None and delivered >= counted) or env.now() >= give_up:
                break
            env.sleep(60)
        (env.evidence / "cloudtrail-delivery-polls.json").write_bytes(a12.json_bytes(polls))
        rc, result = a12.run_collector(
            env.evidence, t_mask=mask, t_close=close,
            run=lambda argv: env.local_result(argv, timeout=COLLECTOR_TIMEOUT))
        passed = rc == 0 and result.get("verdict") == "PASS"
        self.mark("A12_6", {"verdict": "PASS" if passed else "FAIL",
                           "reason": result.get("reason"), "exit_code": rc})
        if not passed:
            raise Stop("a12-6-collector-failed", exit_code=rc or 2)

    def run(self, *, sign):
        sampler = None
        try:
            self.preflight()
            self.publish_idle()
            sampler = self.sampler_factory(self.env, self.scope["sandbox_node"])
            self.open_control(sampler)
            try:
                self.operate(sign, sampler)
            finally:
                self.close_and_restore()
            self.collect_a12(sampler)
        except BaseException as exc:
            if "A12_6" not in self.marks:
                self.mark("A12_6", {"verdict": "FAIL", "reason": str(exc) if isinstance(exc, Stop)
                                    else type(exc).__name__})
            raise
        finally:
            if sampler is not None:
                sampler.stop()

    def publish_idle(self):
        self.env.local([sys.executable, OBSERVE_PREPARE, "idle",
                        "--sequence", str(args_state.get("base_sequence", 1)),
                        "--confirm", "bakata-sbx-c8-storage"])
        self.mark("IDLE_PUBLISHED", {"sequence": args_state.get("base_sequence", 1)})

    def operate(self, sign, sampler):
        env = self.env
        t_stop = dt.datetime.fromisoformat(self.mark("T_STOP"))
        masked = env.host(MASK, timeout=220).strip()
        self.mark("T_MASKED", masked)
        if ("ssm active=inactive enabled=masked cred_present=no" not in masked.splitlines()
                or "FAIL" in masked
                or masked.count("PASS") != 2):
            raise Stop("mask-criteria-failed")
        # Capture the final local counter in the transition, before T_MASK;
        # a probe failure is recorded but does not move or bypass cleanup.
        # The quiet margin keeps the last agent log clearly before T_MASK
        # (obs14 had only 3.1 s), still inside the 300 s transition limit.
        env.sleep(QUIET_SECONDS)
        sampler.sample()
        confirmed = env.now()
        if not 0 <= (confirmed - t_stop).total_seconds() <= 300:
            raise Stop("mask-transition-outside-limit")
        t_mask = dt.datetime.fromisoformat(self.mark("T_MASK", "confirmed", at=confirmed))
        self.mark("T_ARM", env.host_retry(
            "systemctl stop bakata-host-agent-poller@%s.service "
            "bakata-host-agent-sts-broker.service "
            "bakata-host-agent-sts-broker.socket; "
            "systemctl start bakata-host-agent-sts-broker.socket; "
            "systemctl start bakata-host-agent-signal@%s.path; "
            "systemctl is-active bakata-host-agent-signal@%s.path"
            % (INSTANCE, INSTANCE, INSTANCE)).strip())
        polled = env.host_retry(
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
        if self.stage_config is not None:
            self.wait_until(t_mask + dt.timedelta(seconds=FLOW_OFFSET))
            self.capture_preflow()
            self.mark("T_FLOW", {"seconds_after_mask": FLOW_OFFSET})
            base = args_state.get("base_sequence", 1)
            labels = ("OBS1", "STAGE", "INSTALL" if self.install_config else "OBS2")
            for label, sequence in zip(labels, range(base + 1, base + 4)):
                if label == "INSTALL":
                    self.install_operation(sequence, sign)
                else:
                    self.segment_operation(label, sequence, sign)
            return
        not_before = t_mask + dt.timedelta(seconds=SIGN_OFFSET)
        request = env.evidence / "request.json"
        self.observe_request(request, not_before, args_state.get("base_sequence", 1) + 1)
        self.wait_until(not_before)
        print("\a=== ACTION REQUIRED NOW: confirm and sign within %d minutes ===" % 14)
        signed = env.evidence / "signed-approval.json"
        sign(request, signed)
        self.mark("SIGNED", {"file": signed.name})
        self.wait_until(t_mask + dt.timedelta(seconds=FLOW_OFFSET))
        self.capture_preflow()
        bundle = env.evidence / "bundle.json"
        self.prepare_bundle(OBSERVE_PREPARE, ("--request", str(request)), signed, bundle)
        self.mark("T_FLOW", {"seconds_after_mask": FLOW_OFFSET})
        receipt = env.evidence / "dispatch-receipt.json"
        state = self.dispatch(bundle, receipt).get("state")
        self.mark("DISPATCH", {"state": state})
        if state != "dispatched":
            raise Stop("dispatch-" + str(state))
        self.await_host()

    def capture_preflow(self):
        env = self.env
        (env.evidence / "poller-journal-preflow.txt").write_text(env.host(
            "journalctl -u bakata-host-agent-poller@%s.service --no-pager "
            "-o short-iso | tail -n 200" % INSTANCE, check=False),
            encoding="utf-8")

    def observe_request(self, request, not_before, sequence):
        self.env.local([sys.executable, OBSERVE_PREPARE, "request",
                        "--registry", str(self.env.evidence / "owner-keys.json"),
                        "--not-before", not_before.isoformat(), "--sequence", str(sequence),
                        "--output", str(request)])

    def prepare_bundle(self, script, inputs, signed, bundle):
        self.env.local([sys.executable, script, "bundle", *inputs, "--signed", str(signed),
                        "--output", str(bundle)])

    def dispatch(self, bundle, receipt, *, stage_args=None):
        options = ["--observe-profile", "host-health"] if stage_args is None else stage_args
        self.env.local([sys.executable, "scripts/bakata_ops_pull_entry.py", *options,
                        "--bundle", str(bundle), "--dispatch", "true", "--dispatch-enabled", "true",
                        "--output", str(receipt)], check=False)
        return json.loads(receipt.read_text(encoding="utf-8"))

    def segment_operation(self, label, sequence, sign):
        env = self.env
        stage = label == "STAGE"
        prefix = label.lower()
        phase = "request"
        try:
            not_before = env.now()
            request = env.evidence / f"{prefix}-request.json"
            signed = env.evidence / f"{prefix}-signed-approval.json"
            bundle = env.evidence / f"{prefix}-bundle.json"
            receipt = env.evidence / f"{prefix}-dispatch-receipt.json"
            stage_args = None
            if stage:
                identity = stage_identity(env.evidence / "owner-keys.json", not_before, sequence)
                identity_path = env.evidence / "stage-identity.json"
                with identity_path.open("x", encoding="utf-8") as stream:
                    json.dump(identity, stream, sort_keys=True)
                inputs = ["--identity", str(identity_path)]
                for name, option in STAGE_INPUTS.items():
                    inputs.extend((option, self.stage_config[name]))
                env.local([sys.executable, STAGE_PREPARE, "request", *inputs,
                           "--output", str(request)])
                stage_args = ["--operation", "stage", "--plan", self.stage_config["plan"],
                              "--owner-sub", identity["owner_sub"]]
            else:
                self.observe_request(request, not_before, sequence)
                inputs = ["--request", str(request)]
            operation = json.loads(request.read_text(encoding="utf-8"))["operation"]
            binding = {"sequence": sequence, "operation_id": operation["operation_id"]}
            phase = "sign"
            print(f"\a=== ACTION REQUIRED NOW: confirm and sign {label} (sequence {sequence}) ===")
            sign(request, signed)
            self.mark(f"{label}_SIGNED", {**binding, "file": signed.name})
            phase = "bundle"
            self.prepare_bundle(STAGE_PREPARE if stage else OBSERVE_PREPARE, inputs, signed, bundle)
            if stage:
                phase = "poller-stop"
                # The split poller signals any ready slot, so isolate the stage
                # worker before publishing STAGE, not merely before starting it.
                if not self.stop_units([SIGNAL_UNIT, POLLER_UNIT]):
                    raise Stop("stage-poller-stop-unverified")
                self.mark("STAGE_POLLER_STOPPED", binding)
            phase = "dispatch"
            since = env.now().isoformat()
            dispatched = self.dispatch(bundle, receipt, stage_args=stage_args)
            state = dispatched.get("state")
            self.mark(f"{label}_DISPATCH", {**binding, "state": state})
            if state != "dispatched":
                raise Stop("dispatch-" + str(state))
            if any(dispatched.get(name) != value for name, value in binding.items()):
                raise Stop("dispatch-identity-mismatch")
            if stage:
                phase = "start"
                # The signal .path only starts the unprivileged observe executor.
                if env.host(f"systemctl start {STAGE_UNIT} && "
                            f"systemctl is-active {STAGE_UNIT}").strip() != "active":
                    raise Stop("stage-unit-not-active")
            elif label == "OBS2":
                phase = "poller-restart"
                # OBS2 now owns the slot. Rearming any earlier would signal STAGE.
                self.restart_stage_poller(binding)
            phase = "outcome"
            self.await_host(since=since, label=label, binding=binding)
            if stage:
                phase = "stop"
                if not self.stop_units([STAGE_UNIT]):
                    raise Stop("stage-unit-stop-unverified")
        except Stop as exc:
            raise Stop(f"{prefix}-{phase}: {exc}", exit_code=exc.exit_code) from exc
        except (OSError, ValueError, KeyError, TypeError, AttributeError,
                subprocess.SubprocessError) as exc:
            raise Stop(f"{prefix}-{phase}: {type(exc).__name__}") from exc

    def install_operation(self, sequence, sign):
        env = self.env
        evidence = env.evidence
        phase = "request"
        try:
            not_before = env.now()
            identity = install_identity(evidence / "owner-keys.json", not_before, sequence)
            identity_path = evidence / "install-identity.json"
            with identity_path.open("x", encoding="utf-8") as stream:
                json.dump(identity, stream, sort_keys=True)
            owner_act = evidence / "install-owner-act.json"
            request = evidence / "install-request.json"
            signed = evidence / "install-signed-approval.json"
            operation_file = evidence / "install-operation.json"
            payload = evidence / "install-grant-payload.json"
            grant = evidence / "install-grant.json"
            bundle = evidence / "install-bundle.json"
            receipt = evidence / "install-dispatch-receipt.json"
            plan, staging = self.stage_config["plan"], self.stage_config["staging_pins"]
            latch, pins = self.install_config["latch"], self.install_config["install_pins"]
            common = ["--plan", plan, "--staging", staging, "--latch", latch,
                      "--identity", str(identity_path), "--install-pins", pins]
            env.local([sys.executable, INSTALL_REQUEST, *common, "--emit-owner-act",
                       "--output", str(owner_act)])
            env.local([sys.executable, INSTALL_REQUEST, *common,
                       "--owner-act", str(owner_act), "--output", str(request)])
            document = json.loads(request.read_text(encoding="utf-8"))
            operation = document["operation"]
            binding = {"sequence": sequence, "operation_id": operation["operation_id"]}
            # Everything the grant preparation can refuse runs before the first prompt.
            phase = "grant-payload"
            operation_file.write_text(json.dumps(operation, sort_keys=True), encoding="utf-8")
            printed = env.local([
                sys.executable, INSTALL_GRANT_PREPARE, "payload",
                "--target", str(args_state["target_file"]),
                "--operation", str(operation_file), "--latch", latch,
                "--intake-version-id", self.install_config["intake_version_id"],
                "--output", str(payload)])
            instructions = [json.loads(line) for line in printed.splitlines() if line.strip()]
            roles = {}
            for argv in instructions:
                option = lambda name: argv[argv.index(name) + 1]  # noqa: E731
                roles[option("--role")] = argv
            phase = "grant"
            if set(roles) != set(INSTALL_GRANT_ROLES) or len(instructions) != 2:
                raise Stop("install-grant-roles-unexpected")
            def guard_prompt():
                if window_remaining(operation, env.now()) < INSTALL_PROMPT_MARGIN:
                    raise Stop("install-window-expiring")

            phase = "sign"
            guard_prompt()
            print(f"\a=== ACTION REQUIRED NOW: confirm and sign INSTALL (sequence {sequence}) ===")
            sign(request, signed)
            self.mark("INSTALL_SIGNED", {**binding, "file": signed.name})
            rows = {}
            for role in INSTALL_GRANT_ROLES:
                phase = f"grant-{role}"
                argv = roles[role]
                output = evidence / f"install-grant-{role}.json"
                guard_prompt()
                print(f"\a=== ACTION REQUIRED NOW: sign the INSTALL grant row ({role}) ===")
                env.local([sys.executable, INSTALL_GRANT_SIGN,
                           "--custody", (self.install_config["verifier_custody"]
                                         if role == "verifier" else str(args_state["custody"])),
                           "--public", str(args_state["public"]),
                           "--payload", str(payload), "--role", role,
                           "--purpose", argv[argv.index("--purpose") + 1],
                           "--signer-id", argv[argv.index("--signer-id") + 1],
                           "--output", str(output)], interactive=True)
                rows[role] = json.loads(output.read_text(encoding="utf-8"))
                self.mark(f"INSTALL_GRANT_{role.upper()}_SIGNED", {**binding, "file": output.name})
            phase = "bundle"
            grant.write_text(json.dumps({"sandbox_grant": {
                "payload": json.loads(payload.read_text(encoding="utf-8")),
                "owner": rows["owner"], "verifier": rows["verifier"]}}, sort_keys=True),
                encoding="utf-8")
            env.local([sys.executable, INSTALL_PREPARE, "--plan", plan,
                       "--request", str(request), "--registry", str(evidence / "owner-keys.json"),
                       "--owner-act", str(owner_act), "--staging", staging, "--latch", latch,
                       "--signed", str(signed), "--grant", str(grant), "--output", str(bundle)])
            phase = "broker"
            # T_ARM stopped the broker with the SSM cut, but the install unit's
            # per-operation session comes from it (a cached terna expires in
            # 900 s). Bring the socket back before the root unit runs; the
            # close still stops it with every other unit.
            broker = env.host_retry(
                "systemctl start bakata-host-agent-sts-broker.socket; sleep 1; "
                "systemctl is-active bakata-host-agent-sts-broker.socket; true").strip()
            self.mark("INSTALL_BROKER", broker.splitlines()[-1:] or ["unknown"])
            if broker.splitlines()[-1:] != ["active"]:
                raise Stop("install-broker-not-active")
            # Never freeze the lineage for a publication the window cannot accept.
            guard_prompt()
            phase = "dispatch"
            since = env.now().isoformat()
            dispatched = self.dispatch(bundle, receipt, stage_args=[
                "--operation", "install", "--plan", plan, "--owner-sub", identity["owner_sub"],
                "--registry", str(evidence / "owner-keys.json"),
                "--anchor", str(evidence / "anchor.json"),
                "--previous-anchor", str(evidence / "anchor-previous.json")])
            state = dispatched.get("state")
            self.mark("INSTALL_DISPATCH", {**binding, "state": state})
            if state != "dispatched":
                raise Stop("dispatch-" + str(state))
            if any(dispatched.get(name) != value for name, value in binding.items()):
                raise Stop("dispatch-identity-mismatch")
            phase = "start"
            # The root unit is a oneshot: start it without blocking on its 40 min budget.
            started = env.host(f"systemctl start --no-block {INSTALL_UNIT}; sleep 1; "
                               f"systemctl is-active {INSTALL_UNIT}; true").strip()
            unit_state = started.splitlines()[-1:] or ["unknown"]
            self.mark("INSTALL_STARTED", {**binding, "unit": unit_state[-1]})
            if unit_state not in (["active"], ["activating"]):
                # The oneshot may have finished before the probe: its journal,
                # matched by the full binding, decides, never the last row.
                journal = env.host(f"journalctl -u {INSTALL_UNIT} --no-pager "
                                   "-o short-iso | tail -n 80", check=False)
                (evidence / "install-journal.txt").write_text(journal, encoding="utf-8")
                rows = [row for line in journal.splitlines() for row in _json_lines(line)
                        if "state" in row and all(row.get(name) == value
                                                 for name, value in binding.items())]
                row = rows[-1] if rows else {}
                outcome = {"state": row.get("state"), "reason": row.get("reason"),
                           "executed": row.get("executed"),
                           "receipt": bool(row.get("receipt")), "sequence": row.get("sequence")}
                self.mark("INSTALL_OUTCOME", {
                    **binding, "executor_finished_after_flow": False,
                    "journal_lines": len(journal.splitlines()), "outcome": outcome})
                if not (outcome["state"] == "succeeded" and outcome["executed"] is True
                        and outcome["receipt"]):
                    raise Stop("install-unit-not-active")
            phase = "outcome"
            self.await_host(since=since, label="INSTALL", binding=binding)
            phase = "stop"
            if not self.stop_units([INSTALL_UNIT]):
                raise Stop("install-unit-stop-unverified")
        except Stop as exc:
            raise Stop(f"install-{phase}: {exc}", exit_code=exc.exit_code) from exc
        except (OSError, ValueError, KeyError, TypeError, AttributeError,
                subprocess.SubprocessError) as exc:
            raise Stop(f"install-{phase}: {type(exc).__name__}") from exc

    def restart_stage_poller(self, binding):
        env = self.env
        poller_start_attempted = False
        try:
            path = env.host(f"systemctl start {SIGNAL_UNIT} && "
                            f"systemctl is-active {SIGNAL_UNIT}")
            if path.strip() != "active":
                raise Stop("signal-path-not-active")
            poller_start_attempted = True
            both = env.host(f"systemctl start {POLLER_UNIT} && sleep 3 && "
                            f"systemctl is-active {SIGNAL_UNIT} {POLLER_UNIT}")
            if both.splitlines() != ["active", "active"]:
                raise Stop("observe-units-not-active")
            self.mark("STAGE_POLLER_RESTARTED", binding)
        except (Stop, OSError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            failure = {**binding, "poller_start_attempted": poller_start_attempted}
            reason = "stage-poller-restart-unverified"
            if poller_start_attempted:
                # A lost ACK or a crash after start cannot prove that the
                # executor did not consume the published OBS2 operation.
                failure.update(consumption="UNKNOWN",
                               action="Reconcile OBS2 before the next idle publish.")
                reason = "obs2-consumption-unknown"
            self.mark("STAGE_POLLER_RESTART_FAILED", failure)
            if isinstance(exc, KeyboardInterrupt):
                raise
            raise Stop(reason) from exc

    def await_host(self, *, since=None, label=None, binding=None):
        env = self.env
        since = self.marks["T_FLOW"] if since is None else since
        unit = {"STAGE": STAGE_UNIT, "INSTALL": INSTALL_UNIT}.get(label, EXECUTOR_UNIT)
        deadline = env.now() + dt.timedelta(
            seconds=INSTALL_WAIT if label == "INSTALL" else CLAIM_WAIT)
        journal = ""
        done = False
        unit_failed = False
        matched = ""
        stage_retry_seen = False
        while env.now() < deadline:
            journal = env.host(
                "journalctl -u %s "
                "--since '%s' --no-pager -o short-iso | tail -n 80"
                % (unit, since.replace("+00:00", "Z")), check=False)
            if label == "STAGE" and binding is not None:
                # The stage unit is continuous. Its first matching non-pending
                # result is decisive, even if another poll has already logged
                # a replay/reconciliation row for the same delivery.
                for line in journal.splitlines():
                    if matched and "Failed with result" in line:
                        done = unit_failed = True
                        break
                    if done:
                        continue
                    row = next(_json_lines(line), {})
                    if "state" not in row or not all(
                            row.get(key) == value for key, value in binding.items()):
                        continue
                    matched = line
                    state, reason = row["state"], row.get("reason")
                    if ("receipt" in row and row["receipt"] is None
                            and isinstance(state, str) and isinstance(reason, str)
                            and reason in STAGE_RETRYABLE.get(state, ())):
                        stage_retry_seen = True
                    else:
                        done = True
            elif binding is not None:
                # Only this delivery can unblock the next publish. For observe,
                # require systemd to finish this invocation after its outcome.
                matched = ""
                for line in journal.splitlines():
                    if any("state" in row and all(row.get(key) == value
                                                 for key, value in binding.items())
                           for row in _json_lines(line)):
                        matched = line
                    elif matched and ("Deactivated successfully" in line
                                      or "Failed with result" in line):
                        done = True
                        unit_failed = "Failed with result" in line
                        break
            else:
                done = "Deactivated successfully" in journal or "Failed with result" in journal
            if done:
                break
            if label == "INSTALL" and "Failed with result" in journal:
                break
            env.sleep(10)
        journal_file = "executor-journal.txt" if label is None else f"{label.lower()}-journal.txt"
        (env.evidence / journal_file).write_text(journal, encoding="utf-8")
        if label == "INSTALL" and not done:
            # Recorded before any further read can fail: stopping the unit in
            # the cleanup does not reconcile a possibly applied install.
            self.mark("INSTALL_INTERRUPTED", {
                "unit": env.host(f"systemctl is-active {INSTALL_UNIT}; true").strip(),
                "action": "Reconcile the install latch and slot before any next publish."})
        outcome = executor_outcome(journal if binding is None else matched)
        value = {"executor_finished_after_flow": done,
                 "journal_lines": len(journal.splitlines()), "outcome": outcome}
        if label is None:
            self.mark("T_OBS", value)
        else:
            self.mark(f"{label}_OUTCOME", {**binding, **value})
        versions = env.local(
            ["aws", "s3api", "list-object-versions", "--bucket",
             "bakata-sbx-c8-storage", "--prefix",
             "observability/host-agent/bakata-sbx-c8-sandbox/", "--query",
             "Versions[].[Key,VersionId,LastModified,Size]", "--output", "json"])
        (env.evidence / "s3-versions.json").write_text(versions, encoding="utf-8")
        if unit_failed:
            raise Stop("executor-unit-failed")
        if label == "STAGE" and not done and stage_retry_seen:
            raise Stop("executor-outcome-timeout")
        if not done or outcome.get("state") != "succeeded":
            # No point holding the window open for a second cycle.
            raise Stop("executor-outcome-%s-%s" % (
                outcome.get("state"), outcome.get("reason")))
        # A stage that finds the same release already staged promotes nothing
        # (executed False) but still publishes its receipt and leaves the exact
        # candidate in the slot. The install dispatcher re-validates that slot,
        # so only the install segment accepts the no-op; observe stays strict.
        noop = label == "STAGE" and self.install_config is not None
        if binding is not None and (not outcome["receipt"]
                                    or (outcome["executed"] is not True and not noop)):
            raise Stop("executor-receipt-unverified")
        if noop and outcome["executed"] is not True:
            self.mark("STAGE_NOOP", {**binding, "receipt": True,
                                     "reason": outcome.get("reason")})
        if label in ("OBS1", "STAGE", "INSTALL"):
            return
        env.sleep(180)
        poller = env.host("journalctl -u bakata-host-agent-poller@%s.service "
                          "--no-pager -o short-iso | tail -n 200" % INSTANCE,
                          check=False)
        (env.evidence / "poller-journal.txt").write_text(poller, encoding="utf-8")
        self.mark("T_SECOND", {"poller_tail": poller_outcomes(poller)[-3:]})

    def stop_units(self, units):
        env = self.env
        expected = {f"{unit}=inactive" for unit in units}
        for _ in range(3):
            try:
                out = env.host(STOP % {"units": " ".join(units)})
                states = [line for line in out.splitlines()
                          if re.match(r"^bakata-host-agent-\S+=", line)]
                if len(states) == len(expected) and set(states) == expected:
                    return True
            except BaseException:  # noqa: BLE001 - never abandon the restore
                pass
            env.sleep(5)
        return False

    def restore_ssm(self):
        env = self.env
        retries = []
        for _ in range(3):
            try:
                out = env.host(RESTORE).strip()
            except BaseException as exc:  # noqa: BLE001 - never abandon the restore
                retries.append((env.now(), str(exc)[:120]))
                env.sleep(10)
                continue
            lines = out.splitlines()
            healthy = "ssm active=active enabled=enabled cred_present=yes" in lines
            clean = "cred-conflict" not in out and "FAILED" not in out
            if healthy and "sha /root/.aws/credentials: OK" in lines and clean:
                return retries, (env.now(), out)
            if healthy:
                # The agent is up, so another mutating restore cannot re-prove
                # the bytes it already restored (it may even rotate them).
                # Report the state for manual verification instead of retrying.
                return retries, (None, out)
            retries.append((env.now(), out[:160]))
            env.sleep(10)
        return retries, None

    def close_and_restore(self):
        env = self.env
        units = [unit.format(i=INSTANCE) for unit in UNITS]
        closed = False
        # SSM's own restart events (control channel, role token) happen while the
        # restore command runs. Align its start to a second strictly after close.
        # Defer evidence writes until after restoration so a failed log write
        # cannot prevent the host recovery.
        try:
            closed = self.stop_units(units)
        finally:
            close_at = env.now()
            next_second = (close_at + dt.timedelta(seconds=1)).replace(microsecond=0)
            try:
                self.wait_until(next_second)
            finally:
                began = env.now().replace(microsecond=0)
                retries, verified = self.restore_ssm()
                self.mark("T_CLOSE" if closed else "CLOSE_UNVERIFIED",
                          "units inactive" if closed else "manual check required", at=close_at)
                for at, reason in retries:
                    self.mark("RESTORE_RETRY", reason, at=at)
                if verified is None:
                    self.mark("RESTORE_FAILED", "manual intervention required")
                elif verified[0] is None:
                    self.mark("RESTORE_UNVERIFIED", verified[1][:160])
                elif began <= close_at:
                    self.mark("RESTORE_FAILED", "manual verification required")
                else:
                    healthy_at, out = verified
                    self.mark("T_RESTORE", out, at=began)
                    self.mark("T_RESTORE_VERIFIED", at=healthy_at)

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
    parser.add_argument("--stage-segment-config", type=Path,
                        help="opt in to observe/stage/observe (base+1/+2/+3), only after "
                             "runbook §3.7 gates; poller paused before STAGE publication and "
                             "restarted after OBS2 publication; reconcile OBS2 before publishing "
                             "idle if its consumption is unknown. JSON paths relative to the config: "
                             "plan, fixture, auxiliary, staging_pins, migration_policy, executor_package")
    parser.add_argument("--install-segment-config", type=Path,
                        help="requires --stage-segment-config: run observe/stage/INSTALL "
                             "(base+1/+2/+3, no observe after STAGE) and the root install unit. "
                             "Signs the install approval and both sandbox grant rows "
                             "interactively. JSON: latch and install_pins (paths relative to "
                             "the config), intake_version_id (literal), "
                             "verifier_custody (the separate verifier custody root)")
    parser.add_argument("--ssm-node", default=a12.NODE,
                        help="sandbox SSM managed-node ID (default: %(default)s)")
    parser.add_argument("--lead-seconds", type=int, default=LEAD_SECONDS,
                        help="pre-mask lead from T_OPEN, at least %d s (default: %%(default)s)"
                             % MIN_LEAD_SECONDS)
    parser.add_argument("--post-seconds", type=int, default=POST_SECONDS,
                        help="minimum dwell after healthy restore (default: %(default)s)")
    args = parser.parse_args(argv)
    try:
        a12.build_scope(args.ssm_node)
    except ValueError as exc:
        parser.error(f"--ssm-node: {exc}")
    if args.lead_seconds < MIN_LEAD_SECONDS or args.post_seconds < 1:
        parser.error("--lead-seconds must be >= %d and --post-seconds must be positive"
                     % MIN_LEAD_SECONDS)
    stage_config = None
    if args.stage_segment_config is not None:
        try:
            stage_config = stage_inputs(args.stage_segment_config)
        except (OSError, ValueError) as exc:
            parser.error(f"--stage-segment-config: {exc}")
    install_config = None
    if args.install_segment_config is not None:
        if stage_config is None:
            parser.error("--install-segment-config requires --stage-segment-config")
        try:
            install_config = install_inputs(args.install_segment_config)
            if (Path(install_config["verifier_custody"]).resolve()
                    == Path(args.custody).resolve()):
                parser.error("--install-segment-config: verifier_custody must differ "
                             "from --custody (separate identities)")
        except (OSError, ValueError) as exc:
            parser.error(f"--install-segment-config: {exc}")
    args.evidence.mkdir(parents=True)
    for name, source in (("owner-keys.json", args.owner_keys),
                         ("owner-trust.json", args.trust),
                         ("anchor.json", args.anchor),
                         ("anchor-previous.json", args.previous_anchor)):
        (args.evidence / name).write_bytes(source.read_bytes())
    args_state.update(custody=args.custody, public=args.public,
                       base_sequence=args.base_sequence, target_file=args.target_file,
                       anchor=str(args.anchor), trust=str(args.trust))
    env = Env(args.evidence, args.target_file)
    window = Window(env, node=args.ssm_node, lead_seconds=args.lead_seconds,
                     post_seconds=args.post_seconds, stage_config=stage_config,
                     install_config=install_config)
    try:
        window.run(sign=interactive_sign(env))
    except Stop as exc:
        window.mark("STOP", str(exc))
        return exc.exit_code
    return 0


if __name__ == "__main__":
    sys.exit(main())

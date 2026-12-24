"""A12-6 sampling and evidence assembly; the reviewed collector owns verdicts."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import sys
import threading

ACCOUNT = "765761474007"
REGION = "us-east-1"
NODE = "mi-07ab148bcec2eab4d"
EXCLUDED_NODE = "mi-00a0a0f9c8820db5c"
EXCLUDED_ROLE = "BakataProdSSMRole"
TRAIL = "bakata-sbx-c8-ssm-trail"
COLLECTOR = Path(__file__).resolve().parents[1] / "infra" / "host-agent" / "host_agent_a12.py"
CADENCE = 45
MAX_GAP = 120
MAX_SAMPLES = 2000

# Count HealthCheck heartbeat reports since opening, in the main log and any
# retained, uncompressed rotations. Retention loss is not corrected by adding
# an offset: counter regression or missing growth must fail the evidence.
# Never emit a log line, process command line, socket address, or credential.
HOST_PROBE = r"""
set -euo pipefail
export LC_ALL=C TZ=UTC
printf 'observed=%%s\n' "$(date -u +%%FT%%T.%%6NZ)"
printf 'unit_active=%%s\n' "$(systemctl is-active amazon-ssm-agent || true)"
printf 'unit_enabled=%%s\n' "$(systemctl is-enabled amazon-ssm-agent || true)"
pids=$(ps -eo pid=,comm= | awk '$2 ~ /^(amazon-ssm-agen(t)?|ssm-agent-worke(r)?|ssm-document-wo|ssm-session-wor)$/ {print $1}')
printf 'processes=%%s\n' "$(awk 'NF {n++} END {print n+0}' <<< "$pids")"
sockets=$(ss -Htnp state established)
printf 'ssm_connections=%%s\n' "$(awk -v pids="$pids" 'BEGIN {n=split(pids,p,/\n/)}
  {for(i=1;i<=n;i++) if(index($0,"pid=" p[i] ",") && p[i]!="") {count++; break}}
  END {print count+0}' <<< "$sockets")"
shopt -s nullglob
logs=()
for f in /var/log/amazon/ssm/amazon-ssm-agent.log{,.*}; do
  if [[ -f "$f" && "$f" != *.gz ]]; then logs+=("$f"); fi
done
((${#logs[@]} > 0))
newest=$(stat -c '%%y' -- "${logs[@]}" | sort -r | sed -n '1p')
last_log=$(date -u -d "$newest" +%%FT%%T.%%6NZ)
printf 'last_log=%%s\n' "$last_log"
heartbeats=$(awk -v since='%s' \
  'substr($0,1,19) >= since && /HealthCheck.*[Rr]eporting agent health/ {n++}
   END {print n+0}' "${logs[@]}")
printf 'local_heartbeats=%%s\n' "$heartbeats"
"""


def stamp(value):
    if isinstance(value, str):
        value = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.utcoffset() is None:
        raise ValueError("timestamp-not-aware")
    return value.astimezone(dt.timezone.utc).isoformat()


def json_bytes(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                       separators=(",", ":")) + "\n").encode("utf-8")


def build_scope(node=NODE):
    if not re.fullmatch(r"mi-[0-9a-f]{17}", node) or node == EXCLUDED_NODE:
        raise ValueError("invalid-sandbox-node")
    return {"schema": "bakata-a12-scope-v1", "sandbox_node": node,
            "agent_roles": [f"arn:aws:iam::{ACCOUNT}:role/bakata-sbx-c8-ssm"],
            "excluded_nodes": {EXCLUDED_NODE: "foreign-node-not-sandbox"},
            # The foreign node's own agent role: without it the collector cannot
            # link that node's heartbeats to the exclusion and leaves them unresolved.
            "excluded_roles": [f"arn:aws:iam::{ACCOUNT}:role/{EXCLUDED_ROLE}"]}


def build_instrument(*, t_open, t_stop, t_restore, t_count):
    return {"schema": "bakata-a12-instrument-v1", "trail_name": TRAIL,
            "trail_bucket": TRAIL, "trail_prefix": "", "t_open": stamp(t_open),
            "t_stop": stamp(t_stop), "t_restore": stamp(t_restore), "t_count": stamp(t_count)}


def build_agent_state(node, samples):
    return {"schema": "bakata-a12-agent-state-v1", "node": node, "samples": list(samples)}


def collector_verdict(result):
    try:
        row = json.loads(result.stdout)
        if isinstance(row, dict):
            return row
    except (ValueError, UnicodeError):
        pass
    return {"verdict": "FAIL", "reason": "invalid-collector-output"}


def run_collector(evidence_dir, *, t_mask, t_close, run):
    """Invoke the unchanged CLI and preserve its exact stdout and exit status."""
    result = run([sys.executable, str(COLLECTOR), "--account", ACCOUNT, "--region", REGION,
                  "--t-mask", stamp(t_mask), "--t-close", stamp(t_close), "--page-size", "50",
                  "--scope", str(evidence_dir / "scope.json"),
                  "--instrument", str(evidence_dir / "instrument.json"),
                  "--agent-state", str(evidence_dir / "agent-state.json")])
    (evidence_dir / "a12-6-result.json").write_bytes(result.stdout)
    return result.returncode, collector_verdict(result)


def _host_fields(raw):
    lines = raw.decode("ascii").splitlines()
    observed = dict(line.split("=", 1) for line in lines)
    if len(lines) != 7 or set(observed) != {"observed", "unit_active", "unit_enabled",
                                          "processes", "ssm_connections", "local_heartbeats",
                                          "last_log"}:
        raise ValueError("invalid-host-probe")
    stamp(observed["observed"])
    if observed["unit_active"] not in ("active", "inactive", "failed", "activating", "deactivating"):
        raise ValueError("invalid-unit-state")
    if observed["unit_enabled"] not in ("enabled", "disabled", "masked", "static", "indirect"):
        raise ValueError("invalid-enable-state")
    fields = {key: int(observed[key]) for key in ("processes", "ssm_connections", "local_heartbeats")}
    if any(value < 0 for value in fields.values()):
        raise ValueError("invalid-counter")
    return dict(fields, unit_active=observed["unit_active"], unit_enabled=observed["unit_enabled"],
                last_log=stamp(observed["last_log"]))


def _service_fields(response, node, requested):
    metadata = response["ResponseMetadata"]
    request_id, date = metadata["RequestId"], metadata["HTTPHeaders"]["date"]
    if not all(isinstance(value, str) and value.strip() for value in (request_id, date)):
        raise ValueError("missing-response-metadata")
    instance, = response["InstanceInformationList"]
    status = instance["PingStatus"]
    if instance["InstanceId"] != node or status not in ("Online", "ConnectionLost", "Inactive"):
        raise ValueError("invalid-ssm-state")
    last_ping = stamp(instance["LastPingDateTime"])
    raw = json_bytes({"requested_at": stamp(requested),
                      "ResponseMetadata": {"RequestId": request_id, "HTTPHeaders": {"date": date}},
                      "InstanceInformationList": [{"InstanceId": node, "PingStatus": status,
                                                   "LastPingDateTime": last_ping}]})
    return raw, {"ping_status": status, "last_ping": last_ping}


def running(row):
    host, service = row["host"], row["service"]
    return (host["unit_active"] == "active" and host["unit_enabled"] == "enabled"
            and host["processes"] > 0 and host["ssm_connections"] > 0
            and service["ping_status"] == "Online")


class HostProbeTransport(RuntimeError):
    """A retryable SSH transport failure with a fixed, non-sensitive reason."""


class Sampler:
    """Serialize scheduled and explicit boundary probes; failures are never evidence."""

    def __init__(self, env, node, *, waiter=None):
        self.env, self.node = env, node
        self._observations, self._hashes, self._index, self._failures = [], set(), 0, 0
        self._lock, self._probe_lock = threading.Lock(), threading.Lock()
        self._halt = threading.Event()
        self._wait = self._halt.wait if waiter is None else waiter
        self._thread = self._opened = self._count = None

    def sample(self, *, running_after=None):
        with self._probe_lock:
            return self._sample(running_after)

    def _failed(self, exc, index=None, at=None):
        with self._lock:
            self._failures += 1
        # Do not log stdout, stderr, exception messages or API response bodies.
        row = {"at": stamp(at) if at is not None else None,
               "index": index, "error": type(exc).__name__}
        if isinstance(exc, HostProbeTransport):
            row["reason"] = self._transport_reason(exc)
        try:
            with (self.env.evidence / "sample-failures.jsonl").open("ab") as log:
                log.write(json_bytes(row))
        except OSError:
            pass

    @staticmethod
    def _transport_reason(exc):
        reason = str(exc)
        return reason if reason in {"ssh-exit-255", "ssh-timeout"} else "ssh-transport"

    def _read_host(self, probe, index):
        try:
            return self.env.host_bytes(probe, timeout=15)
        except HostProbeTransport as exc:
            with (self.env.evidence / "sample-retries.jsonl").open("ab") as log:
                log.write(json_bytes({"at": stamp(self.env.now()), "index": index,
                                      "reason": self._transport_reason(exc)}))
        return self.env.host_bytes(probe, timeout=15)

    def _sample(self, running_after):
        at = index = None
        try:
            at = self.env.now()
            if self._opened is None:
                self._opened = at
            with self._lock:
                if self._count is not None and at > self._count:
                    return None
                index = self._index
                self._index += 1
            probe = HOST_PROBE % self._opened.strftime("%Y-%m-%d %H:%M:%S")
            host_raw = self._read_host(probe, index)
            host = _host_fields(host_raw)
            prefix = self.env.evidence / f"sample-{index:04d}"
            prefix.with_name(prefix.name + "-host.raw").write_bytes(host_raw)
            requested = self.env.now()
            service_raw, service = _service_fields(self.env.describe_node(self.node),
                                                   self.node, requested)
            prefix.with_name(prefix.name + "-service.raw").write_bytes(service_raw)
            finished = self.env.now()
            host["raw_sha256"] = hashlib.sha256(host_raw).hexdigest()
            service["raw_sha256"] = hashlib.sha256(service_raw).hexdigest()
            row = {"at": stamp(at), "host": host, "service": service}
            if running_after is not None and (not running(row) or
                    dt.datetime.fromisoformat(service["last_ping"])
                    <= dt.datetime.fromisoformat(running_after)):
                # A readiness observation, not a counted running control.
                return None
            with self._lock:
                if self._count is not None and finished > self._count:
                    return None
                digests = {host["raw_sha256"], service["raw_sha256"]}
                if (self._observations and at <= self._observations[-1][0]
                        or len(digests) != 2 or self._hashes.intersection(digests)
                        or len(self._observations) >= MAX_SAMPLES):
                    raise ValueError("invalid-sample-series")
                self._observations.append((at, finished, row))
                self._hashes.update(digests)
            return row
        except Exception as exc:
            self._failed(exc, index, at)
            return None

    def start(self, *, first_at):
        def loop():
            try:
                next_at = first_at + dt.timedelta(seconds=CADENCE)
                while not self._halt.is_set():
                    if self._wait(max(0, (next_at - self.env.now()).total_seconds())):
                        return
                    begun = self.env.now()
                    self.sample()
                    next_at = begun + dt.timedelta(seconds=CADENCE)
            except Exception as exc:
                self._failed(exc)

        worker = threading.Thread(target=loop, name="a12-ssm-sampler", daemon=True)
        worker.start()
        self._thread = worker

    def set_count(self, counted):
        with self._lock:
            self._count = counted

    def stop(self):
        self._halt.set()
        if self._thread is not None:
            self._thread.join(timeout=45)

    def finish(self, opened, counted, *, boundaries=()):
        with self._lock:
            observations, failures = list(self._observations), self._failures
        if self._thread is not None and self._thread.is_alive():
            raise ValueError("sampler-did-not-stop")
        if failures:
            raise ValueError(f"probe-failures: {failures}")
        # A split host/service observation cannot prove either side of a
        # transition it spans. Keep its raw files but recheck resulting gaps.
        coherent = [(start, row) for start, end, row in observations
                    if not any(start < boundary < end for boundary in boundaries)]
        times = [start for start, _ in coherent]
        if len(times) < 2 or times[0] < opened or times[-1] > counted:
            raise ValueError("invalid-sample-coverage")
        bounds = [opened, *times, counted]
        if any((b - a).total_seconds() > MAX_GAP for a, b in zip(bounds, bounds[1:])):
            raise ValueError("sample-gap")
        return build_agent_state(self.node, (row for _, row in coherent))

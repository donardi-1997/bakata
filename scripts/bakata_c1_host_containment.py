"""Read-only host route/scheduler evidence for a reviewed C1 transaction.

This is one component of containment, not an activation authority. A separate
approved policy must pin the expected evidence and the caller must verify
effective WP/AS containment and exact runtime identities. Do not self-enroll
a live host or write an approval from this collector.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

import bakata_prod_upstream as up
import bakata_c1_swap_journal as j

POLICY = Path("/etc/bakata-commerce/host-containment.json")
SCHEMA = "bakata-c1-host-containment-v1"
CRON_DIRS = tuple(Path("/etc") / name for name in (
    "cron.d", "cron.hourly", "cron.daily", "cron.weekly", "cron.monthly"))
CRONTAB = Path("/etc/crontab")
SPOOL = Path("/var/spool/cron/crontabs")
SCHEDULER = ("bakata-scheduler-runner.service", "bakata-scheduler-runner.timer")
UNITS = ("bakata-prod-runtime.service", "bakata-wordpress-upstream.service",
         "bakata-wordpress-upstream-prepare.service", "bakata-wordpress-upstream.socket")
MAX_FILE = 2 * 1024 * 1024


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def command(*args):
    result = subprocess.run(args, capture_output=True, timeout=15,
                            env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin", "LANG":"C"})
    j.require(result.returncode == 0 and len(result.stdout) <= MAX_FILE,
              "c1-host-evidence-command-failed")
    return result.stdout


def read_private(path, *, private=False):
    path = Path(path)
    for parent in path.parents:
        row = parent.lstat()
        j.require(stat.S_ISDIR(row.st_mode) and row.st_uid == 0 and not row.st_mode & 0o022,
                  "c1-host-evidence-parent-unsafe")
    row = path.lstat()
    j.require(stat.S_ISREG(row.st_mode) and row.st_uid == 0 and row.st_nlink == 1
              and not row.st_mode & 0o022 and row.st_size <= MAX_FILE
              and (not private or stat.S_IMODE(row.st_mode) in (0o400,0o600)),
              "c1-host-evidence-file-unsafe")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd,"rb") as stream:
        actual = os.fstat(stream.fileno())
        j.require((row.st_dev,row.st_ino,row.st_size) ==
                  (actual.st_dev,actual.st_ino,actual.st_size), "c1-host-evidence-file-drift")
        raw = stream.read(MAX_FILE+1)
    j.require(len(raw) == row.st_size, "c1-host-evidence-file-drift")
    return raw


def nginx_evidence(raw):
    # The reviewed digest binds the *entire* nginx -T configuration. These
    # conservative checks supplement it; this is not a general nginx parser.
    text = raw.decode("utf-8",errors="strict")
    routes = re.findall(r"(?m)^\s*proxy_pass\s+([^;]+);",text)
    j.require(bool(routes) and all(x.strip()=="http://127.0.0.1:8080" for x in routes)
              and not re.search(r"(?m)^\s*(?:fastcgi_pass|uwsgi_pass|scgi_pass|grpc_pass|stream\s*\{)",text),
              "c1-host-route-drift")
    return {"nginx_sha256":sha(raw),"proxy_routes":len(routes)}


def cron_evidence():
    files = {str(CRONTAB):sha(read_private(CRONTAB))}
    for directory in CRON_DIRS:
        info = directory.lstat()
        j.require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
                  "c1-host-cron-directory-unsafe")
        for path in sorted(directory.iterdir()):
            files[str(path)] = sha(read_private(path))
    if SPOOL.exists() or SPOOL.is_symlink():
        info = SPOOL.lstat()
        # crontabs normally has a special sticky group mode. No entries are
        # accepted by this prelaunch contract, even if they are empty.
        j.require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0
                  and not list(SPOOL.iterdir()), "c1-host-user-crontab-present")
    return files


def collect():
    j.require(os.geteuid()==0 and Path("/proc/sys/kernel/hostname").read_text().strip()==up.HOST,
              "c1-host-identity-drift")
    evidence = nginx_evidence(command("/usr/sbin/nginx","-T"))
    evidence["cron_sha256"] = cron_evidence()
    # Pin all timer unit names, including installed inactive timers. Do not
    # compare timestamps or accept timer jobs from unknown packages.
    raw = command("/usr/bin/systemctl","list-unit-files","--type=timer","--no-legend","--no-pager")
    timers = {}
    for line in raw.decode().splitlines():
        fields = line.split()
        j.require(len(fields)>=2 and fields[0].endswith(".timer") and fields[0] not in timers,
                  "c1-host-timer-inventory-invalid")
        timers[fields[0]] = fields[1]
    evidence["timers"] = timers
    evidence["units_sha256"] = {
        unit:sha(command("/usr/bin/systemctl","cat",unit)) for unit in UNITS}
    for unit in SCHEDULER:
        state = command("/usr/bin/systemctl","show","--property=ActiveState","--value",unit).strip()
        job = command("/usr/bin/systemctl","show","--property=Job","--value",unit).strip()
        j.require(state in (b"inactive",b"failed") and job in (b"",b"0"),
                  "c1-host-scheduler-active")
    return evidence


def require_match(policy,evidence):
    j.require(type(policy) is dict and set(policy)=={"schema","host","review","expected"}
              and policy["schema"]==SCHEMA and policy["host"]==up.HOST
              and isinstance(policy["review"],str) and bool(policy["review"].strip())
              and type(policy["expected"]) is dict, "c1-host-containment-policy-invalid")
    j.require(set(evidence)=={"nginx_sha256","proxy_routes","cron_sha256","timers","units_sha256"}
              and type(evidence["proxy_routes"]) is int and evidence["proxy_routes"]>0,
              "c1-host-containment-evidence-invalid")
    j.require(policy["expected"]==evidence,"c1-host-containment-evidence-drift")


def verify_host():
    policy = json.loads(read_private(POLICY,private=True),object_pairs_hook=j.unique)
    require_match(policy,collect())

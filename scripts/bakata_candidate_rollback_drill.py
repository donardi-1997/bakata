#!/usr/bin/env python3
"""Exercise a failed immutable mount switch and rollback on isolated WP v3 only.

The BPR-only trial intentionally lacks auxiliary fonts. This is a negative
rollback drill, NOT a production deployment or a prior-version compatibility
test. A journal is retained even on failure for manual recovery.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import bakata_candidate_wp_drill as wp

STANDBY = wp.WP + "-rollback-standby"
TRIAL = wp.WP + "-rollback-trial"
JOURNAL = wp.STATE / "wp-rollback-journal.json"
RECEIPT = wp.STATE / "wp-rollback-receipt.json"
PURPOSE = "isolated-wp-recovery"
FONT = "wp-content/themes/bakata/assets/fonts/inter.woff2"


def command(*args, timeout=90):
    done = subprocess.run(args, capture_output=True, timeout=timeout)
    if done.returncode:
        raise RuntimeError("docker-command-failed:" + args[1])
    return done.stdout


def inspect(name):
    return json.loads(command("docker", "inspect", name))[0]


def journal(status, **detail):
    record = {"schema": "bakata-isolated-rollback-v1", "status": status,
              "candidate": "bakata-prod-2gb", "wp_container": wp.WP,
              "original_runtime": wp.RUNTIME, "trial_artifact": wp.ARTIFACT,
              **detail}
    temp = JOURNAL.with_name(JOURNAL.name + ".incoming")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(json.dumps(record, sort_keys=True, separators=(",", ":")).encode() + b"\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, JOURNAL)
    directory = os.open(JOURNAL.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def expected_mounts(info, release):
    mounts = {m["Destination"]: m for m in info["Mounts"]}
    if mounts["/var/www/html"].get("Name") != wp.WP_VOLUME:
        raise ValueError("volume-drift")
    for relative in ("wp-content/themes/bakata", "wp-content/plugins/bakata-core"):
        mount = mounts.get("/var/www/html/" + relative, {})
        if (mount.get("Source") != str(release / relative)
                or mount.get("Type") != "bind" or mount.get("RW") is not False):
            raise ValueError("mount-drift")


def home_ok():
    # No response body or customer data is returned to the host.
    php = ('error_reporting(0);$c=stream_context_create(["http"=>'
           '["timeout"=>8,"follow_location"=>0,"ignore_errors"=>true,'
           '"header"=>"Host: bakata.store\\r\\n"]]);'
           '$b=@file_get_contents("http://' + wp.WP + '/",false,$c);'
           '$h=$http_response_header??[];'
           'exit(count($h)&&preg_match("/^HTTP\\/\\S+ 200 /",$h[0])'
           '&&$b!==false&&strlen($b)>0?0:2);')
    return subprocess.run(
        ["docker", "run", "--rm", "--network", wp.NETWORK, "--read-only",
         "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
         "--entrypoint", "php", wp.WP_IMAGE, "-r", php],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=40
    ).returncode == 0


def wait_home():
    for _ in range(12):
        if home_ok():
            return True
        time.sleep(2)
    return False


def main():
    result = {"schema": "bakata-isolated-rollback-v1", "candidate": "bakata-prod-2gb",
              "production_activated": False, "public_ports": False}
    stopped = False
    old_id = None
    try:
        if (os.geteuid() or Path("/proc/sys/kernel/hostname").read_text().strip()
                != "ip-172-26-0-229"):
            raise ValueError("wrong-candidate")
        if any(p.exists() or p.is_symlink() for p in (JOURNAL, RECEIPT)):
            raise ValueError("existing-journal-or-receipt")
        for name in (STANDBY, TRIAL):
            if subprocess.run(["docker", "inspect", name],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
                raise ValueError("existing-rollback-container")
        old = inspect(wp.WP)
        db = inspect(wp.DB)
        net = json.loads(command("docker", "network", "inspect", wp.NETWORK))[0]
        if (not old["State"]["Running"] or not db["State"]["Running"]
                or old["Config"]["Labels"].get("bakata.purpose") != PURPOSE
                or old["HostConfig"]["NetworkMode"] != wp.NETWORK
                or old["HostConfig"]["PortBindings"] != {}
                or old["HostConfig"]["RestartPolicy"]["Name"] != "no"
                or not net["Internal"] or net.get("Labels", {}).get("bakata.purpose") != PURPOSE
                or not wp.BASE_RELEASE.is_dir()
                or not (wp.RELEASE / FONT).is_file()
                or (wp.BASE_RELEASE / FONT).exists()
                or not wp.STATE.joinpath("wp-functional.env").is_file()):
            raise ValueError("unsafe-preflight")
        expected_mounts(old, wp.RELEASE)
        old_id = old["Id"]
        if not wait_home():
            raise RuntimeError("baseline-http-failed")
        journal("baseline-verified", original_container_id=old_id)
        # Trial is created while the original serves the internal-only probe.
        command("docker", "create", "--name", TRIAL, "--network", wp.NETWORK,
                "--restart", "no", "--memory", "640m", "--cpus", "1",
                "--no-healthcheck", "--label", wp.LABEL,
                "--env-file", str(wp.STATE / "wp-functional.env"),
                "-v", wp.WP_VOLUME + ":/var/www/html",
                *[arg for rel in ("wp-content/themes/bakata", "wp-content/plugins/bakata-core")
                  for arg in ("--mount", "type=bind,src=" + str(wp.BASE_RELEASE / rel)
                              + ",dst=/var/www/html/" + rel + ",readonly")],
                wp.WP_IMAGE)
        trial = inspect(TRIAL)
        expected_mounts(trial, wp.BASE_RELEASE)
        if trial["HostConfig"]["PortBindings"] != {} or trial["HostConfig"]["NetworkMode"] != wp.NETWORK:
            raise ValueError("trial-isolation-drift")
        journal("trial-created", original_container_id=old_id, trial_container_id=trial["Id"])
        command("docker", "stop", wp.WP, timeout=120)
        stopped = True
        command("docker", "rename", wp.WP, STANDBY)
        journal("standby-renamed", original_container_id=old_id, trial_container_id=trial["Id"])
        command("docker", "rename", TRIAL, wp.WP)
        command("docker", "start", wp.WP, timeout=120)
        expected_mounts(inspect(wp.WP), wp.BASE_RELEASE)
        # A deterministic failed gate: the BPR-only trial lacks the three fonts.
        if subprocess.run(["docker", "exec", wp.WP, "test", "-f",
                           "/var/www/html/" + FONT], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=15).returncode == 0:
            raise ValueError("negative-gate-not-triggered")
        result["negative_font_gate_rejected"] = True
        journal("trial-rejected", original_container_id=old_id, trial_container_id=trial["Id"])
    except Exception as exc:
        result.update(error_class=type(exc).__name__, reason=str(exc))
    finally:
        if stopped:
            try:
                present = subprocess.run(["docker", "inspect", wp.WP],
                                         capture_output=True, timeout=15)
                if present.returncode == 0:
                    current = json.loads(present.stdout)[0]
                    if current["Id"] != old_id:
                        if current["Id"] != trial["Id"]:
                            raise ValueError("unknown-current-container")
                        command("docker", "rm", "-f", wp.WP, timeout=120)
                else:
                    current = None
                if current is None or current["Id"] != old_id:
                    original = inspect(STANDBY)
                    if original["Id"] != old_id:
                        raise ValueError("standby-identity-drift")
                    command("docker", "rename", STANDBY, wp.WP)
                if not inspect(wp.WP)["State"]["Running"]:
                    command("docker", "start", wp.WP, timeout=120)
                restored = inspect(wp.WP)
                expected_mounts(restored, wp.RELEASE)
                result["original_container_restored"] = restored["Id"] == old_id
                result["home_after_rollback_200"] = wait_home()
                result["font_after_rollback_present"] = subprocess.run(
                    ["docker", "exec", wp.WP, "test", "-f", "/var/www/html/" + FONT],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15).returncode == 0
                result["rollback_complete"] = all(
                    result.get(key) for key in ("negative_font_gate_rejected",
                                                "original_container_restored",
                                                "home_after_rollback_200",
                                                "font_after_rollback_present"))
                journal("rolled-back" if result["rollback_complete"] else "rollback-check-failed",
                        original_container_id=old_id, trial_container_id=trial["Id"])
            except Exception as exc:
                result["rollback_complete"] = False
                result["rollback_error_class"] = type(exc).__name__
        else:
            # Only remove our own unstarted trial if no switch was performed.
            candidate = subprocess.run(["docker", "inspect", TRIAL], capture_output=True, timeout=15)
            if candidate.returncode == 0:
                item = json.loads(candidate.stdout)[0]
                if item["Config"]["Labels"].get("bakata.purpose") == PURPOSE:
                    command("docker", "rm", "-f", TRIAL)
        result["status"] = "passed" if result.get("rollback_complete") else "blocked"
        if JOURNAL.exists():
            result["journal_sha256"] = hashlib.sha256(JOURNAL.read_bytes()).hexdigest()
        print(json.dumps(result, sort_keys=True), flush=True)
    return 0 if result["status"] == "passed" else 2


if __name__ == "__main__":
    sys.exit(main())

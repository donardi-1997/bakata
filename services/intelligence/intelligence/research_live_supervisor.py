"""Independent lifecycle guard for the single-host live catalog pilot.

Internal candidate API; no live CLI, secret access or resource provisioning.
The trusted deployment must supervise this guard externally as well.
"""
import json
import os
import re
import signal
import subprocess
import time

from .research_live_launcher import RuntimeBinding, _command

ID = re.compile(r"[0-9a-f]{64}")
ATTEMPT = re.compile(r"[0-9a-f]{32}")


class DockerRuntime:
    def __init__(self, binding, command=_command):
        if type(binding) is not RuntimeBinding:
            raise ValueError("Exact runtime binding required")
        self.binding = binding
        self.command = command

    def _run(self, args, timeout=5):
        p = self.command(args, timeout=timeout)
        if p.returncode or len(p.stdout)>1024*1024:
            raise RuntimeError("Docker observation or cleanup failed")
        return p.stdout.decode("utf-8")

    def _ids(self, *filters):
        args = ["container","ls","--all","--quiet","--no-trunc"]
        for value in filters:
            args += ["--filter",value]
        ids = self._run(args).splitlines()
        if len(ids)!=len(set(ids)) or any(not ID.fullmatch(v) for v in ids):
            raise ValueError("Invalid Docker inventory")
        return set(ids)

    def _inspect(self, ident, role):
        if not ID.fullmatch(ident):
            raise ValueError("Full container ID required")
        data = json.loads(self._run(["container","inspect",ident]))
        if not isinstance(data,list) or len(data)!=1:
            raise ValueError("Ambiguous container identity")
        obj = data[0]
        b = self.binding
        labels = obj["Config"]["Labels"] or {}
        expected_image = {"proxy":b.proxy_image,"database":b.database_image,"worker":b.worker_image}[role]
        if (obj["Id"]!=ident or obj["Image"]!=expected_image
                or labels.get("bakata.pilot.run")!=b.run
                or labels.get("bakata.pilot.role")!=role
                or labels.get("bakata.pilot.until")!=str(b.until)):
            raise ValueError("Container identity mismatch")
        if role=="worker":
            attempt = labels.get("bakata.pilot.attempt","")
            if (not ATTEMPT.fullmatch(attempt)
                    or obj["Name"]!="/bk-pilot-page-"+attempt
                    or obj["HostConfig"]["NetworkMode"]!="container:"+b.database):
                raise ValueError("Worker identity mismatch")
        elif ident!=getattr(b,role):
            raise ValueError("Unexpected fixed container")
        return obj

    def observe(self):
        for role in ("proxy","database"):
            obj = self._inspect(getattr(self.binding,role),role)
            if (obj["State"]["Status"]!="running"
                    or obj["State"]["Running"] is not True
                    or obj["HostConfig"]["RestartPolicy"]["Name"] not in ("","no")):
                raise RuntimeError("Fixed runtime unavailable")

    def _remove(self, ident, role):
        # An absent container is acceptable only after successful inventory.
        ids = self._ids("id="+ident)
        if not ids:
            return
        if ids!={ident}:
            raise ValueError("Container inventory mismatch")
        self._inspect(ident,role)
        result = self._run(["container","rm","--force",ident],timeout=8).strip()
        if result!=ident or self._ids("id="+ident):
            raise RuntimeError("Container removal unconfirmed")

    def remove_fixed(self, role):
        if role not in ("proxy","database"):
            raise ValueError("Unknown fixed runtime")
        self._remove(getattr(self.binding,role),role)

    def remove_workers(self):
        ids = self._ids("label=bakata.pilot.run="+self.binding.run,
                        "label=bakata.pilot.role=worker")
        failed = False
        for ident in sorted(ids):
            try:
                self._remove(ident,"worker")
            except Exception:
                failed = True
        if failed or self._ids("label=bakata.pilot.run="+self.binding.run,
                               "label=bakata.pilot.role=worker"):
            raise RuntimeError("Worker cleanup unconfirmed")

    def confirm_absent(self):
        if (self._ids("id="+self.binding.proxy) or
                self._ids("id="+self.binding.database) or
                self._ids("label=bakata.pilot.run="+self.binding.run)):
            raise RuntimeError("Pilot containers remain")


def terminate_child(child):
    """The caller must start its coordinator in its own process session."""
    if child.poll() is not None:
        return
    try:
        if os.getpgid(child.pid)!=child.pid:
            raise RuntimeError("Coordinator process group unverified")
        os.killpg(child.pid,signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        child.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(child.pid,signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.wait(timeout=2)


def supervise(runtime, child, until, *, clock=time.time, monotonic=time.monotonic,
              sleep=time.sleep, terminate=terminate_child, egress=None):
    """Bound coordinator lifetime, cut egress and reconcile scoped containers.

    Caller owns the child and must not restart it or the proxy. Preserve the
    ledger and evidence on every outcome. No cleanup of host files or volumes
    is attempted here; those require independently reviewed ownership.
    """
    if type(until) is not int or until!=runtime.binding.until:
        raise ValueError("Exact pilot deadline required")
    if egress is not None and (egress.binding.run!=runtime.binding.run or egress.until!=until):
        raise ValueError("Egress supervisor scope mismatch")
    now = clock()
    limit = monotonic()+max(0,min(1800,until-now))
    reason = "deadline" if until>now+1800 else None
    try:
        while reason is None:
            if clock()>=until or monotonic()>=limit:
                reason = "deadline"
                break
            try:
                if egress is not None:
                    egress.observe()
                runtime.observe()
                code = child.poll()
            except Exception:
                reason = "observation-failed"
                break
            if clock()>=until or monotonic()>=limit:
                reason = "deadline"
                break
            if code is not None:
                reason = "completed" if code==0 else "coordinator-failed"
                break
            sleep(.25)
    finally:
        failures = []
        # Cut the known egress path even if the coordinator is stuck.
        # Then terminate the creator before enumerating dynamic workers.
        actions = (() if egress is None else (("egress",egress.close),)) + (
                ("proxy",lambda:runtime.remove_fixed("proxy")),
                ("coordinator",lambda:terminate(child)),
                ("workers",runtime.remove_workers),
                ("database",lambda:runtime.remove_fixed("database")),
                ("inventory",runtime.confirm_absent))
        for name, action in actions:
            try:
                action()
            except Exception:
                failures.append(name)
        if failures:
            raise RuntimeError("Pilot cleanup unconfirmed: "+",".join(failures)) from None
    if reason!="completed":
        raise RuntimeError("Pilot aborted: "+str(reason))
    return {"state":"coordinator-exited-zero","containers":"absent",
            "host_files":"not-verified","volumes":"not-verified",
            "egress":"closed" if egress is not None else "not-managed"}

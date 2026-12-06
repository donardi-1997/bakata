"""Real Docker staged provisioning and boot rehearsal; GitHub-hosted disposable runner only."""
from contextlib import closing
import fcntl
import os
from pathlib import Path
import secrets
import signal
import tempfile
import time

from intelligence.dropify_capture import policy
from intelligence.research_live_pilot import PilotLedger
from intelligence.research_live_recovery import load_binding
from intelligence.research_live_staging import StagedPlan, StageDocker, stage
from research_live_pki import packages
from intelligence.research_live_staged_recovery import load_intent, recover_staged
from unittest.mock import patch
from research_live_staged_service import run_once


def rehearse(worker_image,database_image,proxy_image,*,interrupt=False):
    if (os.geteuid()!=0 or os.environ.get("GITHUB_ACTIONS")!="true"
            or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted"):
        raise ValueError("Disposable hosted rehearsal only")
    if not interrupt:
        with tempfile.TemporaryDirectory(prefix="bk-live-service-") as temp:
            state=Path(temp).resolve()
            result=run_once(state,(worker_image,database_image,proxy_image))
            if result!={"state":"synthetic-cycle-completed","provider_calls":0,
                       "doctor":"passed","ledger":"preserved"}:
                raise RuntimeError("One-shot service result mismatch")
            binding=load_binding(state)
            plan,review=load_intent(state)
            if binding is None or not (binding.root/"ledger.sqlite").is_file():
                raise RuntimeError("Durable service evidence missing")
            recover_staged(plan,review,binding,StageDocker(plan))
            # Simulate a second service start: immutable claim forbids replay.
            try:
                run_once(state,(worker_image,database_image,proxy_image))
            except (ValueError,FileExistsError):
                pass
            else:
                raise RuntimeError("Service replay unexpectedly allowed")
            print("One-shot controller: real Docker bootstrap/doctor, cleanup, durable evidence and replay denial PASS",flush=True)
            return
    run="pilot-ci-stage-"+secrets.token_hex(8)
    until=int(time.time())+300
    with tempfile.TemporaryDirectory(prefix="bk-live-stage-") as temp:
        state=Path(temp).resolve()
        runs=state/"runs"
        runs.mkdir(mode=0o700)
        root=runs/run
        root.mkdir(mode=0o700)
        fd=os.open(state/"lifecycle.lock",os.O_CREAT|os.O_EXCL|os.O_RDWR,0o600)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with packages(root,run,until) as pki, closing(PilotLedger.initialize(
                    root/"ledger.sqlite",policy(run,"7",1,1,until,"ci","a"*64),
                    now=int(time.time()))) as ledger:
                os.chown(root/"ledger.sqlite",0,33)
                (root/"ledger.sqlite").chmod(0o640)
                # Local synthetic DB password only; no supplier credential.
                pw=root/"db-password"
                pw.write_text(secrets.token_hex(32))
                os.chown(pw,33,33)
                pw.chmod(0o400)
                plan=StagedPlan(run,until,worker_image,database_image,proxy_image,root,pki/"client")
                docker=StageDocker(plan)
                if interrupt:
                    # Real child SIGKILL at a quiescent pre-publication boundary.
                    # Parent retains the exclusive lock; no concurrent creator.
                    pid=os.fork()
                    if pid==0:
                        def interrupt_publication(*args):
                            os.kill(os.getpid(),signal.SIGKILL)
                        try:
                            with patch("intelligence.research_live_staging.persist_binding",
                                       side_effect=interrupt_publication):
                                stage(state,plan,StageDocker(plan))
                        except BaseException:
                            os._exit(2)
                        os._exit(3)
                    _,status=os.waitpid(pid,0)
                    if not os.WIFSIGNALED(status) or os.WTERMSIG(status)!=signal.SIGKILL:
                        raise RuntimeError("SIGKILL injection missed")
                    if load_binding(state) is not None:
                        raise RuntimeError("Unexpected published binding")
                    saved_plan,review=load_intent(state)
                    if saved_plan!=plan:
                        raise RuntimeError("Staged recovery intent mismatch")
                    for _ in range(2):
                        result=recover_staged(saved_plan,review,None,StageDocker(saved_plan))
                        if result["state"]!="staged-reconciled":
                            raise RuntimeError("Orphan recovery result mismatch")
                    if pw.exists() or pki.exists() or ledger.status()["state"]!="ready":
                        raise RuntimeError("Orphan recovery evidence mismatch")
                    print("Pre-manifest SIGKILL: exact Docker resource reconciliation and repeated cleanup PASS",flush=True)
                    return
        finally:
            os.close(fd)

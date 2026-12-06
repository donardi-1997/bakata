"""Real Docker staged provisioning and boot rehearsal; GitHub-hosted disposable runner only."""
from contextlib import closing
import fcntl
import os
from pathlib import Path
import secrets
import tempfile
import time

from intelligence.dropify_capture import policy
from intelligence.research_live_pilot import PilotLedger
from intelligence.research_live_recovery import load_binding, cleanup_private_files
from intelligence.research_live_staging import StagedPlan, StageDocker, stage, teardown
from research_live_pki import packages
from intelligence.research_live_staged_boot import boot_and_doctor


def rehearse(worker_image,database_image,proxy_image):
    if (os.geteuid()!=0 or os.environ.get("GITHUB_ACTIONS")!="true"
            or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted"):
        raise ValueError("Disposable hosted rehearsal only")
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
                binding=stage(state,plan,docker)
                try:
                    if load_binding(state)!=binding:
                        raise RuntimeError("Durable staged binding mismatch")
                    if ledger.status()["state"]!="ready":
                        raise RuntimeError("Unexpected reservation")
                    # Both resources must still be in created state.
                    docker.verify("container",binding.database,"database")
                    docker.verify("container",binding.proxy,"proxy")
                    boot=boot_and_doctor(state,binding,docker)
                    if boot!={"database":"healthy","wordpress":"bootstrapped",
                             "doctor":"passed","proxy":"not-started","provider_calls":0}:
                        raise RuntimeError("Synthetic boot result mismatch")
                finally:
                    result=teardown(binding,docker)
                    cleanup_private_files(binding)
                if (not (root/"ledger.sqlite").is_file() or not (state/"current.json").is_file()
                        or not (state/"staged-intent.json").is_file() or pw.exists() or pki.exists()
                        or ledger.status()["state"]!="ready"):
                    raise RuntimeError("Staged cleanup or evidence mismatch")
                if result!={"containers":"absent","networks":"absent","provider_calls":0}:
                    raise RuntimeError("Staged cleanup result mismatch")
                print("Staged provisioning and boot: real Docker, both networks internal, tmpfs DB, WordPress bootstrap/doctor, durable binding and cleanup PASS; provider calls zero",flush=True)
        finally:
            os.close(fd)

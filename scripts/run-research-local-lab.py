"""Run only in a trusted disposable rootful Linux Docker environment."""
import fcntl
import os
from pathlib import Path
import stat
import subprocess
import time
import uuid

from research_mtls_local import fixture_packages

ROOT=Path(__file__).resolve().parents[1]
COMPOSE=ROOT/"infra/research-lab/compose.json"
PEER=ROOT/"scripts/research_lab_peer.py"
DOCKER=["docker","--host","unix:///var/run/docker.sock"]


def command(args, env, timeout):
    subprocess.run(args, cwd=ROOT, env=env, timeout=timeout, check=True)


def run():
    if os.geteuid()!=0 or os.getuid()!=0:
        raise ValueError("Trusted disposable Linux root runner required")
    if not stat.S_ISSOCK(Path("/var/run/docker.sock").stat().st_mode):
        raise ValueError("Local Docker socket required")
    fd=os.open("/run/lock/bakata-research-lab.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode & 0o077:
            raise ValueError("Invalid lab lock")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        token=uuid.uuid4().hex[:16]
        project="bakata-lab-"+token
        image="bakata-research-lab:"+token
        # Explicit local daemon, no AWS credentials or inherited endpoint/proxy variables.
        env={"PATH":"/usr/local/bin:/usr/bin:/bin","HOME":"/root","DOCKER_CONFIG":"/root/.docker"}
        compose=DOCKER+["compose","--project-name",project,"--file",str(COMPOSE)]
        try:
            command(DOCKER+["build","--network","none","--file",
                "infra/research-aws/proxy.Dockerfile","--tag",image,"."],env,300)
            until=int(time.time())+180
            with fixture_packages("fixture-lab-"+token,until) as root:
                lab=dict(env,BAKATA_LAB_IMAGE=image,BAKATA_LAB_UNTIL=str(until),
                         BAKATA_LAB_PROXY_PACKAGE=str(root/"proxy"),
                         BAKATA_LAB_WORKER_PACKAGE=str(root/"worker"),
                         BAKATA_LAB_PEER_SCRIPT=str(PEER))
                try:
                    command(compose+["config","--quiet"],lab,15)
                    command(compose+["up","-d","--no-build","--pull","never","proxy"],lab,30)
                    ready_by=time.time()+15
                    while True:
                        logs=subprocess.check_output(compose+["logs","proxy"],cwd=ROOT,env=lab,
                                                     timeout=5,text=True)
                        if "fixture-proxy-ready" in logs:
                            break
                        if time.time()>=ready_by:
                            raise ValueError("Synthetic proxy listener did not become ready")
                        time.sleep(.2)
                    command(compose+["up","--no-build","--pull","never","--no-deps",
                        "--abort-on-container-exit","--exit-code-from","probe","probe"],lab,90)
                finally:
                    command(compose+["down","--volumes","--remove-orphans","--timeout","5"],lab,30)
        finally:
            # Unique image tag created by this run only; never prune shared resources.
            subprocess.run(DOCKER+["image","rm",image],cwd=ROOT,env=env,timeout=20,check=False)
    finally:
        os.close(fd)


if __name__=="__main__":
    run()

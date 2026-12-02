"""Hosted CI only: root owns ephemeral PKI, worker and proxy get separate mounts."""
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid
from research_local_watchdog import DockerPair, supervise
from research_local_watchdog_faults import exercise
from research_mtls_local import fixture_packages, PROXY_UID

ROOT=Path(__file__).resolve().parents[1]

def main():
    if os.geteuid()!=0 or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted":
        raise ValueError("Disposable hosted CI required")
    tag,temp,python,scenario=sys.argv[1:]
    if scenario not in ("normal","crash","window1","window2","window1-recovery","window2-crash","window1-missing","window2-missing"):
        raise ValueError("Explicit lab scenario required")
    if not re.fullmatch(r"bk-research-[0-9]+-[0-9]+",tag):
        raise ValueError("Invalid local project")
    temp=Path(temp)
    if temp.is_symlink() or not temp.is_dir() or not str(temp).startswith("/tmp/"):
        raise ValueError("Invalid CI scratch path")
    net,db,worker,proxy=tag+"-net",tag+"-db",tag+"-worker",tag+"-proxy"
    image=tag+":fixture"
    proxy_image=tag+":proxy"
    env={"PATH":"/usr/local/bin:/usr/bin:/bin","HOME":"/root","DOCKER_CONFIG":"/root/.docker"}
    docker=["docker","--host","unix:///var/run/docker.sock"]
    def call(args,timeout=30,check=True):
        return subprocess.run(args,env=env,cwd=ROOT,timeout=timeout,check=check)
    def inspect(args):
        return subprocess.check_output(docker+args,env=env,cwd=ROOT,timeout=10,text=True).strip()
    if inspect(["network","inspect","--format","{{.Internal}}",net])!="true":
        raise ValueError("Internal network required")
    for name in (proxy,worker):
        if call(docker+["inspect",name],check=False).returncode==0:
            raise ValueError("Existing fixture container")
    if call(docker+["image","inspect",proxy_image],check=False).returncode==0:
        raise ValueError("Existing fixture image")
    call(docker+["build","--network","none","--file","infra/research-aws/proxy.Dockerfile","--tag",proxy_image,"."],300)
    token=uuid.uuid4().hex
    window={"window1":"1-2","window2":"3-3","window1-recovery":"1-2","window2-crash":"3-3","window1-missing":"1-2","window2-missing":"3-3"}.get(scenario,"")
    run=("fixture-multi-w0001" if window=="1-2" else "fixture-multi-w0002") if window else "fixture-persistent-ci-"+scenario
    ledger=temp/"receipts"/("fixture-multi.sqlite" if window else "capture.sqlite")
    if ledger.is_symlink() or ledger.exists()!=(window=="3-3"):
        raise ValueError("Unexpected scenario ledger identity")
    # PKI name unique per hosted run; worker only gets its own files, group 33.
    try:
        if scenario=="normal":
            exercise(docker,env,ROOT,proxy_image)
        until=int(time.time())+300
        with fixture_packages("fixture-"+tag[12:],until) as pki:
            wp=pki/"worker"
            for file in wp.iterdir(): os.chown(file,0,33)
            os.chown(wp,0,33)
            common=["--pull=never","--read-only","--cap-drop","ALL","--security-opt","no-new-privileges",
                    "--pids-limit","64","--memory","768m","-e",f"BAKATA_RESEARCH_UNTIL={until}","-e",f"BAKATA_RESEARCH_WINDOW={window}"]
            try:
                proxy_id=inspect(["run","-d","--label","bakata.lab.token="+token,"--label","bakata.lab.role=proxy","--name",proxy,"--network",net,"--ip","172.30.254.2",
                    "--user",f"{PROXY_UID}:{PROXY_UID}","--mount",f"type=bind,src={pki/'proxy'},dst=/pki,readonly",
                    "--mount",f"type=bind,src={ROOT/'scripts/research_lab_catalog_proxy.py'},dst=/lab/catalog.py,readonly",
                    "-e","BAKATA_RESEARCH_LOCAL_MTLS=1","--entrypoint","python"]+common+[proxy_image,"-I","/lab/catalog.py"])
                for _ in range(30):
                    if "local-catalog-proxy-ready" in inspect(["logs",proxy]): break
                    time.sleep(.5)
                else: raise ValueError("Local proxy not ready")
                worker_id=inspect(["run","-d","--label","bakata.lab.token="+token,"--label","bakata.lab.role=worker","--name",worker,"--network","container:"+db,
                    "--tmpfs","/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777",
                    "--tmpfs","/opt/bakata/wp/wp-content/uploads:rw,nosuid,nodev,noexec,size=64m,uid=33,gid=33,mode=0775",
                    "--mount",f"type=bind,src={wp},dst=/run/bakata-lab-pki,readonly",
                    "--mount",f"type=bind,src={ROOT/'scripts/research-lab-catalog.php'},dst=/opt/bakata/research-lab-catalog.php,readonly",
                    "--mount",f"type=bind,src={temp/'exchange'},dst=/exchange",
                    "-e","BAKATA_RESEARCH_FIXTURE=1","-e","BAKATA_RESEARCH_PERSIST=1",
                    "-e","BAKATA_RESEARCH_LOCAL_MTLS=1","-e",f"BAKATA_RESEARCH_RUN={run}"]+common+[image])
                pair=DockerPair(docker,env,ROOT,token=token,worker=worker_id,proxy=proxy_id)
                base=["sudo","-n","-u","#33","-g","#33","--","env","GITHUB_ACTIONS=true",
                    "RUNNER_ENVIRONMENT=github-hosted","AWS_EC2_METADATA_DISABLED=true",
                    f"PYTHONPATH={temp/'coordinator-test'}"]
                script=[python,str(temp/"coordinator-test/local.py")]
                mode="capture" if scenario=="normal" else "crash"
                args=[str(ledger),run,str(until)]
                if window:
                    script=[python,str(temp/"coordinator-test/window.py")]
                    mode="crash" if scenario=="window2-crash" else "missing" if scenario=="window2-missing" else "capture"
                    args=[str(ledger),run,str(until),window,uuid.uuid4().hex]
                child=subprocess.Popen(base+script+[mode]+args+[str(temp/"exchange")],
                    env=env,cwd=ROOT,start_new_session=True)
                if scenario not in ("crash","window2-crash","window2-missing"):
                    result=supervise(pair,child,until)
                    print("local paired supervision:",result,flush=True)
                else:
                    try:
                        supervise(pair,child,until)
                    except RuntimeError as exc:
                        if str(exc)!="Local capture aborted: coordinator-failed" or child.poll()!={"crash":82,"window2-crash":83,"window2-missing":84}[scenario]:
                            raise
                    else:
                        raise ValueError("Injected coordinator failure was not detected")
                if not all(pair.observe(role).stopped for role in ("worker","proxy")):
                    raise ValueError("Pair termination not confirmed")
                # Independent process, no exchange argument, after both containers stopped.
                if window:
                    # Recovery gets no exchange and runs after confirmed stop.
                    # Remove both containers first to make transport unavailable.
                    if scenario in ("window2-crash","window2-missing"):
                        call(docker+["rm","-fv",worker_id,proxy_id])
                        if scenario=="window2-missing":
                            import shutil
                            shutil.rmtree(temp/"exchange")
                            call(base+script+["blocked"]+args,30)
                        else:
                            call(base+script+["recover"]+args,30)
                    else:
                        call(base+script+["verify"]+args,30)
                else:
                    verify_mode="verify" if scenario=="normal" else "recover"
                    call(base+script+[verify_mode]+args,30)
            finally:
                call(docker+["rm","-fv",worker,proxy],check=False)
    finally:
        call(docker+["image","rm",proxy_image],check=False)

if __name__=="__main__": main()

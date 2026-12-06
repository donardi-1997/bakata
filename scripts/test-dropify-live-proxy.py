"""Hosted CI only. Build exact proxy and exercise client in the live WP image."""
from contextlib import closing
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from intelligence.dropify_capture import policy
from intelligence.research_live_pilot import PilotLedger
from research_live_pki import packages,openssl,PROXY_UID
from research_live_staging_lab import rehearse

ROOT=Path(__file__).resolve().parents[1]
DOCKER=["docker","--host","unix:///var/run/docker.sock"]
ENV={"PATH":"/usr/local/bin:/usr/bin:/bin","HOME":"/root","DOCKER_CONFIG":"/root/.docker"}

def call(args,*,timeout=30,check=True):
    return subprocess.run(DOCKER+args,env=ENV,cwd=ROOT,timeout=timeout,check=check,
                          stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)

def output(args,timeout=30):
    return call(args,timeout=timeout).stdout.strip()

def main():
    if os.geteuid()!=0 or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted":
        raise ValueError("Hosted disposable CI only")
    image,=sys.argv[1:]
    if not re.fullmatch(r"bk-live-candidate-[0-9]+-[0-9]+:smoke",image):
        raise ValueError("Exact CI image required")
    image_id=output(["image","inspect","--format","{{.Id}}",image])
    if not re.fullmatch(r"sha256:[0-9a-f]{64}",image_id):
        raise ValueError("Image identity unavailable")
    tag=image.split(":")[0]+"-tls"
    proxy_image=tag+":proxy";proxy=tag+"-proxy";net=tag+"-net";client=tag+"-client"
    for args in (["image","inspect",proxy_image],["network","inspect",net],["container","inspect",proxy],["container","inspect",client]):
        if call(args,check=False).returncode==0:raise ValueError("Unexpected existing resource")
    try:
        call(["build","--network","none","-f","infra/research-aws/live-proxy.Dockerfile","-t",proxy_image,"."],timeout=240)
        if output(["image","inspect","--format","{{.Config.User}}",proxy_image])!="65534:65534":
            raise ValueError("Unexpected proxy user")
        if call(["run","--rm","--network","none",proxy_image],check=False).returncode==0:
            raise ValueError("Proxy should be disabled by default")
        # The live-worker smoke has already pulled this exact MariaDB image.
        database_id=output(["image","inspect","--format","{{.Id}}",
            "mariadb@sha256:3142de550b6cd60c30636e2b260eb2f923fe10a5675e88dc86a8ea09eacda8c5"])
        proxy_id=output(["image","inspect","--format","{{.Id}}",proxy_image])
        rehearse(image_id,database_id,proxy_id)
        rehearse(image_id,database_id,proxy_id,interrupt=True)
        call(["network","create","--internal",net])
        if output(["network","inspect","--format","{{.Internal}}",net])!="true":raise ValueError("Internal lab network required")
        with tempfile.TemporaryDirectory(prefix="bk-live-tls-") as name:
            parent=Path(name)
            now=int(time.time());until=now+180
            with packages(parent,"pilot-ci-tls",until) as pki, closing(PilotLedger.initialize(
                parent/"ledger.sqlite",policy("pilot-ci-tls","7",1,1,until,"ci","a"*64),now=now)) as ledger:
                ledger_file=parent/"ledger.sqlite"
                os.chown(ledger_file,0,PROXY_UID);ledger_file.chmod(0o640)
                upstream=parent/"upstream";upstream.mkdir(mode=0o700)
                # Test-only trust anchor for the local upstream, never added to the live CA bundle.
                openssl(upstream,"req","-x509","-newkey","ec","-pkeyopt","ec_paramgen_curve:prime256v1","-nodes",
                        "-days","1","-subj","/CN=api.dropi.co","-addext","subjectAltName=DNS:api.dropi.co",
                        "-keyout","upstream.key","-out","upstream.pem")
                for file in upstream.iterdir():
                    os.chown(file,0,PROXY_UID);file.chmod(0o440)
                os.chown(upstream,0,PROXY_UID);upstream.chmod(0o750)
                trust=parent/"trust";trust.mkdir(mode=0o750);os.chown(trust,0,33)
                shutil.copyfile(upstream/"upstream.pem",trust/"upstream.pem")
                os.chown(trust/"upstream.pem",0,33);(trust/"upstream.pem").chmod(0o440)
                common=["--pull","never","--network",net,"--read-only","--cap-drop","ALL","--security-opt","no-new-privileges","--pids-limit","64","--memory","192m"]
                def mount(src,dst):return ["--mount",f"type=bind,src={src},dst={dst},readonly"]
                call(["run","-d","--name",proxy,"--network-alias","proxy.research.invalid",
                      "-e","BAKATA_CI_LIVE_PROXY_LAB=1","-e",f"BAKATA_PILOT_UNTIL={until}",
                      "--entrypoint","python"]+common
                     +mount(pki/"server","/run/bakata-proxy-server")+mount(ledger_file,"/run/bakata-pilot/ledger.sqlite")
                     +mount(upstream,"/lab-upstream")+mount(ROOT/"scripts/research-live-proxy-lab.py","/lab.py")
                     +[proxy_image,"/lab.py"])
                for _ in range(30):
                    if "synthetic-nested-tls-ready" in output(["logs",proxy]):break
                    time.sleep(.25)
                else:raise ValueError("Synthetic proxy not ready")
                ledger.start_page(now=int(time.time()))
                result=output(["run","--name",client,"--add-host","api.dropi.co:127.0.0.1","--entrypoint","php"]
                    +common+mount(pki/"client","/run/bakata-proxy-client")+mount(trust,"/lab-trust")
                    +mount(ROOT/"scripts/test-research-live-proxy-tls.php","/lab.php")+[image_id,"/lab.php"],timeout=35)
                if "provider calls zero" not in result:raise ValueError("TLS rehearsal marker missing")
                if output(["port",proxy]):raise ValueError("Unexpected published port")
                print(result,flush=True)
    finally:
        call(["rm","-fv",client,proxy],check=False)
        call(["network","rm",net],check=False)
        call(["image","rm",proxy_image],check=False)
if __name__=="__main__":main()

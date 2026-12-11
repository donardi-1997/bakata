"""Hosted CI only. Build exact proxy and exercise client in the live WP image."""
from contextlib import closing
import os
import ipaddress
import json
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
from research_live_capture_lab import rehearse_capture

ROOT=Path(__file__).resolve().parents[1]
DOCKER=["docker","--host","unix:///var/run/docker.sock"]
ENV={"PATH":"/usr/local/bin:/usr/bin:/bin","HOME":"/root","DOCKER_CONFIG":"/root/.docker"}
DATABASE_IMAGE=re.compile(
    r"(?:mariadb|ghcr\.io/dgcosenza/mariadb)@sha256:[0-9a-f]{64}"
    r"|bakata-candidate-mariadb:local"
)

def call(args,*,timeout=30,check=True):
    return subprocess.run(DOCKER+args,env=ENV,cwd=ROOT,timeout=timeout,check=check,
                          stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)

def output(args,timeout=30):
    return call(args,timeout=timeout).stdout.strip()

def main():
    if os.geteuid()!=0 or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted":
        raise ValueError("Hosted disposable CI only")
    if len(sys.argv)!=3:
        raise ValueError("Exact CI worker and database images required")
    image,database_image=sys.argv[1:]
    if not re.fullmatch(r"bk-live-candidate-[0-9]+-[0-9]+:smoke",image):
        raise ValueError("Exact CI image required")
    if not DATABASE_IMAGE.fullmatch(database_image):
        raise ValueError("Exact CI database image required")
    image_id=output(["image","inspect","--format","{{.Id}}",image])
    if not re.fullmatch(r"sha256:[0-9a-f]{64}",image_id):
        raise ValueError("Image identity unavailable")
    tag=image.split(":")[0]+"-tls"
    proxy_image=tag+":proxy";proxy=tag+"-proxy";net=tag+"-net";client=tag+"-client";outnet=tag+"-outnet";origin=tag+"-origin"
    for args in (["image","inspect",proxy_image],["network","inspect",net],["network","inspect",outnet],["container","inspect",origin],["container","inspect",proxy],["container","inspect",client]):
        if call(args,check=False).returncode==0:raise ValueError("Unexpected existing resource")
    try:
        call(["build","--network","none","-f","infra/research-aws/live-proxy.Dockerfile","-t",proxy_image,"."],timeout=240)
        if output(["image","inspect","--format","{{.Config.User}}",proxy_image])!="65534:65534":
            raise ValueError("Unexpected proxy user")
        if call(["run","--rm","--network","none",proxy_image],check=False).returncode==0:
            raise ValueError("Proxy should be disabled by default")
        # Use the same exact database image as the worker smoke (baseline pin
        # or verified same-run candidate); never resolve a different registry tag.
        database_id=output(["image","inspect","--format","{{.Id}}",database_image])
        proxy_id=output(["image","inspect","--format","{{.Id}}",proxy_image])
        rehearse(image_id,database_id,proxy_id)
        rehearse(image_id,database_id,proxy_id,interrupt=True)
        # Explicit, separate subnets permit Docker static IP assignment.
        # Hosted disposable runner only; overlap errors fail the rehearsal.
        for name,subnet in ((net,"10.250.217.0/24"),(outnet,"10.251.217.0/24")):
            call(["network","create","--internal","--subnet",subnet,name])
            if output(["network","inspect","--format","{{.Internal}}",name])!="true":
                raise ValueError("Internal lab network required")
        def network_obj(name):
            return json.loads(output(["network","inspect",name]))[0]
        private_info=network_obj(net)
        egress_info=network_obj(outnet)
        def choose_ip(info):
            config=info["IPAM"]["Config"]
            if len(config)!=1:
                raise ValueError("Exact IPv4 network required")
            subnet=ipaddress.IPv4Network(config[0]["Subnet"])
            candidate=subnet.network_address+10
            if not subnet.is_private or candidate>=subnet.broadcast_address or str(candidate)==config[0].get("Gateway"):
                raise ValueError("Synthetic private address unavailable")
            return str(candidate)
        private_ip=choose_ip(private_info)
        upstream_ip=choose_ip(egress_info)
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
                common=["--pull","never","--dns","127.0.0.1","--read-only","--cap-drop","ALL","--security-opt","no-new-privileges","--pids-limit","64","--memory","192m"]
                def mount(src,dst):return ["--mount",f"type=bind,src={src},dst={dst},readonly"]
                # Exercise the exact immutable production entrypoint before exporting.
                # No reservation exists and both networks are internal; no upstream dial.
                gate=parent/"startup-gate";gate.mkdir(mode=0o755)
                guarded=tag+"-guarded"
                if call(["container","inspect",guarded],check=False).returncode==0:
                    raise ValueError("Unexpected guarded proxy")
                try:
                    call(["create","--name",guarded,"--network",net,"--ip",private_ip,
                          "--group-add",str(PROXY_UID),"-e","BAKATA_RESEARCH_LIVE_PROXY=1",
                          "-e","BAKATA_PILOT_RUN=pilot-ci-tls","-e",f"BAKATA_PILOT_UNTIL={until}",
                          "-e",f"BAKATA_LIVE_PROXY_BIND={private_ip}","-e","BAKATA_LIVE_PROVIDER_IPV4=8.8.8.8"]
                         +common+mount(pki/"server","/run/bakata-proxy-server")
                         +mount(ledger_file,"/run/bakata-pilot/ledger.sqlite")
                         +mount(gate,"/run/bakata-proxy-gate")+[proxy_id])
                    call(["network","connect",outnet,guarded])
                    call(["start",guarded])
                    probe="import socket,sys; s=socket.socket(); s.settimeout(.5); r=s.connect_ex((sys.argv[1],8443)); s.close(); sys.exit(0 if r==0 else 1)"
                    if call(["exec",guarded,"python","-c",probe,private_ip],check=False).returncode==0:
                        raise ValueError("Proxy listened before gate release")
                    marker=gate/"pending"
                    with marker.open("xb") as f:
                        f.write(f"pilot-ci-tls {until}\n".encode("ascii"))
                        f.flush();os.fsync(f.fileno())
                    marker.chmod(0o444);marker.rename(gate/"ready")
                    fd=os.open(gate,os.O_DIRECTORY);os.fsync(fd);os.close(fd)
                    for _ in range(20):
                        if call(["exec",guarded,"python","-c",probe,private_ip],check=False).returncode==0:break
                        time.sleep(.25)
                    else:raise ValueError("Guarded proxy not ready")
                    code=("import socket,ssl,sys; c=ssl.create_default_context(cafile='/client/ca.pem'); "
                          "c.load_cert_chain('/client/client.pem','/client/client.key'); "
                          "s=c.wrap_socket(socket.create_connection((sys.argv[1],8443),timeout=3),server_hostname='proxy.research.invalid'); "
                          "s.settimeout(3); s.sendall(b'CONNECT api.dropi.co:443 HTTP/1.1\\r\\nHost: api.dropi.co:443\\r\\n\\r\\n'); "
                          "assert s.recv(1)==b''; s.close(); print('GUARDED_PROXY_MTLS_NO_RESERVATION_DENIED')")
                    result=output(["run","--rm","--network",net,"--user","33:33","--entrypoint","python"]
                                  +common+mount(pki/"client","/client")+[proxy_id,"-c",code,private_ip],timeout=15)
                    if result!="GUARDED_PROXY_MTLS_NO_RESERVATION_DENIED" or ledger.status()["state"]!="ready":
                        raise ValueError("Unexpected guarded proxy result")
                    print(result,flush=True)
                finally:
                    call(["rm","-fv",guarded],check=False)
                call(["run","-d","--name",origin,"--network",outnet,"--ip",upstream_ip,
                      "--network-alias","upstream.research.invalid",
                      "-e","BAKATA_CI_LIVE_UPSTREAM=1","--entrypoint","python"]+common
                     +mount(upstream,"/lab-upstream")
                     +mount(ROOT/"scripts/research-live-upstream-lab.py","/lab.py")
                     +[proxy_id,"/lab.py"])
                for _ in range(30):
                    if "synthetic-upstream-ready" in output(["logs",origin]):break
                    time.sleep(.25)
                else:raise ValueError("Synthetic upstream not ready")
                call(["create","--name",proxy,"--network",net,"--ip",private_ip,
                      "--network-alias","proxy.research.invalid",
                      "-e","BAKATA_CI_LIVE_PROXY_LAB=1","-e",f"BAKATA_PILOT_UNTIL={until}",
                      "-e",f"BAKATA_CI_PRIVATE_IP={private_ip}","-e",f"BAKATA_CI_UPSTREAM_IP={upstream_ip}",
                      "--entrypoint","python"]+common
                     +mount(pki/"server","/run/bakata-proxy-server")+mount(ledger_file,"/run/bakata-pilot/ledger.sqlite")
                     +mount(ROOT/"scripts/research-live-proxy-lab.py","/lab.py")
                     +[proxy_id,"/lab.py"])
                call(["network","connect",outnet,proxy])
                call(["start",proxy])
                def membership(name,expected,image_id):
                    obj=json.loads(output(["container","inspect",name]))[0]
                    ids={v["NetworkID"] for v in obj["NetworkSettings"]["Networks"].values()}
                    if (ids!=expected or obj["Image"]!=image_id
                            or obj["HostConfig"]["PortBindings"] or obj["HostConfig"]["PublishAllPorts"]):
                        raise ValueError("Unexpected synthetic network membership")
                membership(origin,{egress_info["Id"]},proxy_id)
                membership(proxy,{private_info["Id"],egress_info["Id"]},proxy_id)
                proxy_info=json.loads(output(["container","inspect",proxy]))[0]
                proxy_out_ip=proxy_info["NetworkSettings"]["Networks"][outnet]["IPAddress"]
                if not ipaddress.IPv4Address(proxy_out_ip).is_private:
                    raise ValueError("Synthetic proxy egress IP required")
                for _ in range(30):
                    if "synthetic-nested-tls-ready" in output(["logs",proxy]):break
                    time.sleep(.25)
                else:raise ValueError("Synthetic proxy not ready")
                # From the egress network, the proxy must not listen on 8443.
                output(["exec",origin,"python","-c",
                    "import socket,sys; s=socket.socket(); s.settimeout(2); r=s.connect_ex((sys.argv[1],8443)); s.close(); sys.exit(0 if r else 1)",proxy_out_ip],timeout=5)
                ledger.start_page(now=int(time.time()))
                result=output(["run","--name",client,"--network",net,"--add-host","api.dropi.co:127.0.0.1","-e",f"BAKATA_CI_UPSTREAM_IP={upstream_ip}","-e",f"BAKATA_CI_PRIVATE_IP={private_ip}","--entrypoint","php"]
                    +common+mount(pki/"client","/run/bakata-proxy-client")+mount(trust,"/lab-trust")
                    +mount(ROOT/"scripts/test-research-live-proxy-tls.php","/lab.php")+[image_id,"/lab.php"],timeout=35)
                membership(client,{private_info["Id"]},image_id)
                if "provider calls zero" not in result:raise ValueError("TLS rehearsal marker missing")
                if output(["port",proxy]):raise ValueError("Unexpected published port")
                print(result,flush=True)
                # Separate run and ledger: no reuse of the previous reservation.
                call(["rm","-fv",client,proxy])
                try:
                    rehearse_capture(call=call,output=output,repo=ROOT,tag=tag,net=net,outnet=outnet,
                        private_ip=private_ip,upstream_ip=upstream_ip,worker_image=image_id,
                        database_image=database_id,proxy_image=proxy_id,trust=trust)
                finally:
                    # Print only fixed accepted-offset markers; never dump
                    # upstream logs, header values or request bodies.
                    logs=output(["logs",origin])
                    observed=[int(m) for m in re.findall(
                        r"^Synthetic POST accepted: offset=(0|10|20)$",logs,re.MULTILINE)]
                    print("Synthetic upstream accepted offsets: "+str(observed),flush=True)
                if observed!=[0,10,20]:
                    raise ValueError("Exact upstream request count or order mismatch")
        if os.environ.get("BAKATA_EXPORT_READER_BUNDLE")=="1":
            subprocess.run([sys.executable,str(ROOT/"scripts/export-research-reader-bundle.py"),
                image_id,database_id,proxy_id],cwd=ROOT,check=True,timeout=260)
    finally:
        call(["rm","-fv",client,proxy,origin],check=False)
        call(["network","rm",net,outnet],check=False)
        call(["image","rm",proxy_image],check=False)
if __name__=="__main__":main()

"""Hosted-only full ProductsModel capture against the isolated TLS lab.

Uses the exact existing reader image, real WP HTTP path, synthetic secret
client and actual ledger/archive. Never calls the live launcher preflight
with a synthetic binding or changes the production trust store.
"""
from contextlib import closing
import copy
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import tempfile
import time

from intelligence.dropify_bridge import BridgeArchive
from intelligence.dropify_capture import policy
from intelligence.research_credentials import SecretBinding
from intelligence.research_live_credential_delivery import (
    ADMISSION_SCHEMA, binding_ref, delivery,
)
from intelligence.research_live_launcher import (
    RuntimeBinding, create_arguments, verify_created_worker, DOCKER, ENV, MAX_OUTPUT,
)
from intelligence.research_live_pilot import PilotLedger, run
from intelligence.research_live_resources import COMPACT_LAB, memory_args, require_capacity
from intelligence.research_live_supervisor import DockerRuntime
from research_live_pki import packages

RUN="pilot-ci-capture"
STORE="7"
TOKEN="ci-only-token-canary"
# Validation-only sentinel, identical to the proxy lab policy sentinel.
# Never dial this IP: the shared reader namespace has only its closed bridge.
VALIDATION_IP="8.8.8.8"
ID=re.compile(r"[0-9a-f]{64}")
IMAGE=re.compile(r"sha256:[0-9a-f]{64}")


class SyntheticSecretClient:
    def __init__(self,binding):
        self.binding=binding
        self.calls=0

    def get_secret_value(self,**kwargs):
        self.calls+=1
        if not 1<=self.calls<=3 or kwargs!={"SecretId":self.binding.arn,
                "VersionId":self.binding.version,"VersionStage":"AWSCURRENT"}:
            raise ValueError("Unexpected synthetic secret access")
        return {"ARN":self.binding.arn,"VersionId":self.binding.version,
                "VersionStages":["AWSCURRENT"],"SecretString":json.dumps({
                    "schema":"bakata-dropify-research-secret-v1","store_id":STORE,
                    "token":TOKEN})}


def verify_lab_worker(obj,binding,scope,ca):
    # Only the hosted lab may mount an extra trust anchor; the production
    # launcher still enforces its original three-mount contract unchanged.
    expected="/opt/bakata/wp/wp-includes/certificates/ca-bundle.crt"
    mounts=obj["Mounts"]
    trust=[m for m in mounts if m.get("Destination")==expected]
    if (len(trust)!=1 or trust[0].get("Source")!=str(ca)
            or trust[0].get("Type")!="bind" or trust[0].get("RW") is not False):
        raise ValueError("Synthetic trust mount mismatch")
    tmpfs=obj["HostConfig"].get("Tmpfs") or {}
    if set(tmpfs)!={"/tmp","/var/www/html"}:
        raise ValueError("Unexpected synthetic tmpfs")
    for m in mounts:
        if m.get("Type")=="tmpfs" and m.get("Destination") not in tmpfs:
            raise ValueError("Unexpected temporary mount")
    normalized=copy.deepcopy(obj)
    normalized["Mounts"]=[m for m in mounts if m.get("Destination")!=expected]
    verify_created_worker(normalized,binding,scope,3,profile=COMPACT_LAB)


def rehearse_capture(*,call,output,repo,tag,net,outnet,private_ip,upstream_ip,
                      worker_image,database_image,proxy_image,trust):
    if (os.geteuid()!=0 or os.environ.get("GITHUB_ACTIONS")!="true"
            or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted"
            or not re.fullmatch(r"bk-live-candidate-[0-9]+-[0-9]+-tls",tag)
            or not all(IMAGE.fullmatch(i) for i in (worker_image,database_image,proxy_image))):
        raise ValueError("Hosted capture lab only")
    if (ipaddress.IPv4Address(private_ip) not in ipaddress.IPv4Network("10.250.217.0/24")
            or ipaddress.IPv4Address(upstream_ip) not in ipaddress.IPv4Network("10.251.217.0/24")):
        raise ValueError("Synthetic endpoints required")
    def inspect(kind,ident):
        data=json.loads(output([kind,"inspect",ident]))
        if len(data)!=1:
            raise ValueError("Unexpected lab identity")
        return data[0]
    nets=[inspect("network",n) for n in (net,outnet)]
    if any(n["Internal"] is not True or n["Driver"]!="bridge" for n in nets):
        raise ValueError("Closed lab networks required")
    private,egress=[n["Id"] for n in nets]
    if private==egress or any(not ID.fullmatch(i) for i in (private,egress)):
        raise ValueError("Exact lab network IDs required")
    require_capacity(COMPACT_LAB)
    db_name=tag+"-capture-db"
    proxy_name=tag+"-capture-proxy"
    for name in (db_name,proxy_name):
        if call(["container","inspect",name],check=False).returncode==0:
            raise ValueError("Existing lab resource")
    secret=SecretBinding("arn:aws:secretsmanager:us-east-1:000000000000:secret:bakata/research/dropify/ci-only-ABC123",
                         "a"*32,"000000000000",STORE)
    client=SyntheticSecretClient(secret)
    now=int(time.time())
    until=now+240
    ca=trust/"upstream.pem"
    if not ca.is_file() or ca.is_symlink() or ca.resolve()!=ca:
        raise ValueError("Synthetic trust anchor missing")
    with tempfile.TemporaryDirectory(prefix="bk-live-capture-") as temp:
        root=Path(temp).resolve()
        pw=root/"db-password"
        pw.write_text(secrets.token_hex(32))
        os.chown(pw,33,33)
        pw.chmod(0o400)
        def mount(src,dst):
            return ["--mount",f"type=bind,src={src},dst={dst},readonly"]
        def labels(role):
            return ["--label","bakata.pilot.run="+RUN,"--label","bakata.pilot.role="+role,
                    "--label","bakata.pilot.until="+str(until)]
        # Two distinct commitments, exactly as the production admission: the
        # ledger plan carries sweep provenance, the admission carries the
        # exact synthetic secret binding and provider store.
        plan=policy(RUN,STORE,1,3,until,"ci",
                    hashlib.sha256(b"bakata-live-capture-lab-provenance-v1").hexdigest())
        admission={"schema":ADMISSION_SCHEMA,"plan":plan,
                   "credential_ref":binding_ref(secret),"credential_store":STORE}
        with packages(root,RUN,until) as pki, closing(PilotLedger.initialize(
                root/"ledger.sqlite",plan,now=now)) as ledger:
            os.chown(ledger.path,0,33)
            ledger.path.chmod(0o640)
            db=proxy=None
            binding=None
            try:
                db=output(["run","-d","--pull=never","--name",db_name,"--network",private,
                    "--dns","127.0.0.1","--add-host","api.dropi.co:"+VALIDATION_IP,
                    "--restart=no","--log-driver","none",*memory_args(COMPACT_LAB,"database"),"--cpus",".5",
                    "--tmpfs","/var/lib/mysql:rw,nosuid,nodev,size=256m,mode=0750",
                    *labels("database"),"-e","MARIADB_DATABASE=research","-e","MARIADB_USER=research",
                    "-e","MARIADB_PASSWORD_FILE=/run/bakata-private/db-password",
                    "-e","MARIADB_RANDOM_ROOT_PASSWORD=1",
                    *mount(pw,"/run/bakata-private/db-password"),database_image,
                    "--innodb-buffer-pool-size=64M","--max-connections=12","--performance-schema=OFF",
                    "--tmp-table-size=8M","--max-heap-table-size=8M"])
                if not ID.fullmatch(db):raise ValueError("Database identity uncertain")
                for _ in range(60):
                    if call(["exec",db,"healthcheck.sh","--connect","--innodb_initialized"],
                            timeout=5,check=False).returncode==0:
                        break
                    time.sleep(.5)
                else:raise ValueError("Synthetic database not healthy")
                # Actual isolated reader bootstrap; no provider credentials.
                common=["run","--rm","--pull=never","--network","container:"+db,
                        "--read-only","--tmpfs","/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777",
                        "--tmpfs","/var/www/html:rw,nosuid,nodev,noexec,size=16m,mode=0755",
                        "--user","33:33","--cap-drop","ALL","--security-opt","no-new-privileges",
                        "--pids-limit","64",*memory_args(COMPACT_LAB,"worker"),"--cpus",".75","--log-driver","none",
                        "-e","BAKATA_RESEARCH_LIVE_PILOT=1",*mount(pw,"/run/bakata-private/db-password")]
                call(common+[worker_image,"bootstrap"],timeout=90)
                if output(common+[worker_image,"doctor"],timeout=30)!="LIVE_CANDIDATE_BOOT_PASS":
                    raise ValueError("Synthetic doctor failed")
                # Real WP-CLI eval-file regression, before any reservation,
                # secret read or running proxy. Must reach PHP's controlled
                # denial, rather than a compiler fatal or shell failure.
                denied=call(common+["-e","BAKATA_PILOT_RUN="+RUN,
                    "-e","BAKATA_PILOT_STORE="+STORE,"-e","BAKATA_PILOT_LAST=3",
                    "-e","BAKATA_PILOT_UNTIL="+str(until),
                    *mount(ledger.path,"/run/bakata-pilot/ledger.sqlite"),
                    worker_image,"page",RUN,STORE,"1","0"*32],timeout=20,check=False)
                if (denied.returncode==0 or "Live catalog page blocked or uncertain" not in denied.stderr
                        or "Fatal error" in denied.stderr or ledger.status()["state"]!="ready"):
                    raise ValueError("Real WP-CLI entry did not deny missing reservation cleanly")
                print("WP-CLI live page entry: controlled missing-reservation denial PASS",flush=True)
                proxy=output(["create","--pull=never","--name",proxy_name,"--network",net,
                    "--ip",private_ip,"--network-alias","proxy.research.invalid","--dns","127.0.0.1",
                    "--read-only","--cap-drop","ALL","--security-opt","no-new-privileges",
                    "--group-add","33","--pids-limit","64",*memory_args(COMPACT_LAB,"proxy"),
                    "--restart=no",*labels("proxy"),"-e","BAKATA_CI_LIVE_PROXY_LAB=1",
                    "-e","BAKATA_CI_LAB_RUN="+RUN,"-e","BAKATA_PILOT_UNTIL="+str(until),
                    "-e","BAKATA_CI_PRIVATE_IP="+private_ip,"-e","BAKATA_CI_UPSTREAM_IP="+upstream_ip,
                    "--entrypoint","python",*mount(pki/"server","/run/bakata-proxy-server"),
                    *mount(ledger.path,"/run/bakata-pilot/ledger.sqlite"),
                    *mount(repo/"scripts/research-live-proxy-lab.py","/lab.py"),proxy_image,"/lab.py"])
                if not ID.fullmatch(proxy):raise ValueError("Proxy identity uncertain")
                call(["network","connect",egress,proxy])
                call(["start",proxy])
                for _ in range(30):
                    if "synthetic-nested-tls-ready" in output(["logs",proxy]):break
                    time.sleep(.25)
                else:raise ValueError("Synthetic capture proxy not ready")
                binding=RuntimeBinding(RUN,until,worker_image,db,database_image,
                    proxy,proxy_image,private,egress,root,pki/"client","a"*64)
                runtime=DockerRuntime(binding)
                for ident,image,expected,role in ((db,database_image,{private},"database"),
                                               (proxy,proxy_image,{private,egress},"proxy")):
                    obj=inspect("container",ident)
                    if (obj["HostConfig"]["Memory"]!=getattr(COMPACT_LAB,role)*1024*1024
                            or obj["HostConfig"]["MemorySwap"]!=getattr(COMPACT_LAB,role)*1024*1024
                            or obj["Image"]!=image or obj["State"]["Running"] is not True
                            or obj["HostConfig"]["PortBindings"] or obj["HostConfig"]["PublishAllPorts"]
                            or {v["NetworkID"] for v in obj["NetworkSettings"]["Networks"].values()}!=expected):
                        raise ValueError("Capture lab topology mismatch")
                # The shared DB namespace must have exactly its connected
                # private IPv4 route, and no usable IPv6 default route. The
                # validation-only sentinel is never a dial destination.
                routes=output(["exec",db,"cat","/proc/net/route"])
                destinations=[]
                for line in routes.splitlines()[1:]:
                    fields=line.split()
                    if len(fields)<11:raise ValueError("Malformed DB route")
                    network=ipaddress.IPv4Address(bytes.fromhex(fields[1])[::-1])
                    mask=ipaddress.IPv4Address(bytes.fromhex(fields[7])[::-1])
                    if fields[2]!="00000000":
                        raise ValueError("Unexpected gateway in DB namespace")
                    destinations.append(ipaddress.IPv4Network((str(network),str(mask))))
                if destinations!=[ipaddress.IPv4Network("10.250.217.0/24")]:
                    raise ValueError("Unexpected DB namespace route")
                routes6=output(["exec",db,"sh","-c","if test -r /proc/net/ipv6_route; then cat /proc/net/ipv6_route; fi"])
                if any(len(row)>=10 and row[0]=="0"*32 and row[1]=="00" and row[9]!="lo"
                       for row in (line.split() for line in routes6.splitlines())):
                    raise ValueError("Unexpected DB namespace IPv6 route")
                # Exercise WordPress's actual URL validation before reservation.
                # The synthetic host resolves to the policy sentinel via hosts,
                # but only the private mTLS proxy may reach the local upstream.
                probe=output(["run","--rm","--pull=never","--network","container:"+db,
                    "--read-only","--tmpfs","/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777",
                    "--tmpfs","/var/www/html:rw,nosuid,nodev,noexec,size=16m,mode=0755",
                    "--user","33:33","--cap-drop","ALL","--security-opt","no-new-privileges",
                    "--pids-limit","64",*memory_args(COMPACT_LAB,"worker"),"--cpus",".75","--log-driver","none",
                    "-e","BAKATA_RESEARCH_LIVE_PILOT=1",*mount(pw,"/run/bakata-private/db-password"),
                    "--entrypoint","wp",worker_image,"--path=/opt/bakata/wp","--skip-packages",
                    "--user=research_admin","eval",
                    '$u="https://api.dropi.co/integrations/products/index"; '
                    'if(gethostbyname("api.dropi.co")!=="8.8.8.8" || wp_http_validate_url($u)!==$u '
                    '|| wp_http_validate_url("https://192.0.2.1/integrations/products/index")!==false '
                    '|| gethostbyname("proxy.research.invalid")!=="'+private_ip+'" '
                    '|| !is_wp_error(wp_remote_post($u,["timeout"=>1]))) '
                    'throw new RuntimeException("Synthetic URL validation mismatch"); '
                    'echo "URL_VALIDATION_PASS";'],timeout=20)
                if probe!="URL_VALIDATION_PASS" or ledger.status()["state"]!="ready":
                    raise ValueError("Synthetic URL validation preflight failed")
                print("Real WordPress URL validation, TEST-NET denial and unarmed HTTP denial PASS",flush=True)
                def invoke(scope,*,stdin,timeout):
                    # Same page command, stdin framing, ledger and three RO
                    # mounts as the real launcher, plus CI-only trust/tmpfs.
                    require_capacity(COMPACT_LAB,active=("database","proxy"))
                    args=create_arguments(binding,scope,3,profile=COMPACT_LAB)
                    index=args.index(worker_image)
                    args[index:index]=mount(ca,"/opt/bakata/wp/wp-includes/certificates/ca-bundle.crt")
                    deadline=time.monotonic()+timeout
                    phase="create"
                    ident=None
                    try:
                        ident=output(args,timeout=min(8,timeout))
                        if not ID.fullmatch(ident):
                            ident=None
                            raise ValueError("Synthetic page identity uncertain")
                        phase="inspect"
                        obj=runtime._inspect(ident,"worker")
                        phase="verify"
                        verify_lab_worker(obj,binding,scope,ca)
                        phase="attach"
                        # Lab only: preserve safe fixed diagnostics, never
                        # emit raw argv, output, stderr, frame or exception.
                        p=subprocess.run([*DOCKER,"start","--attach","--interactive",ident],
                            env=ENV,input=stdin,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                            timeout=max(.001,deadline-time.monotonic()),check=False)
                        if p.returncode or not 0<len(p.stdout)<=MAX_OUTPUT:
                            print("Synthetic attach status: exit="+str(p.returncode)
                                +" stdout_bytes="+str(len(p.stdout))
                                +" page_block="+str(b"Live catalog page blocked" in p.stderr)
                                +" connector_block="+str(b"Catalog page blocked" in p.stderr)
                                +" php_fatal="+str(b"Fatal error" in p.stderr)
                                +" strict_types_fatal="+str(b"strict_types declaration must be the very first statement" in p.stderr)
                                +" undefined_function="+str(b"Call to undefined function" in p.stderr)
                                +" type_error="+str(b"TypeError" in p.stderr),flush=True)
                            checkpoints=re.findall(rb"^Live page checkpoint: admission=([01]) proxy=([01])\r?$",p.stderr,re.MULTILINE)
                            if len(checkpoints)==1:
                                admission,proxy_used=checkpoints[0]
                                print("Synthetic connector checkpoints: admission="+admission.decode()
                                      +" proxy="+proxy_used.decode(),flush=True)
                            raise ValueError("Synthetic page execution failed")
                        return p.stdout
                    except Exception as exc:
                        if phase=="verify" and isinstance(exc,ValueError) and str(exc) in (
                                "Synthetic trust mount mismatch","Unexpected synthetic tmpfs","Unexpected temporary mount",
                                "Worker environment mismatch","Worker fixture environment present","Worker mounts mismatch","Worker runtime mismatch"):
                            print("Synthetic inspection rejection: "+str(exc),flush=True)
                        print("Synthetic page failure: phase="+phase+" type="+type(exc).__name__,flush=True)
                        raise
                    finally:
                        if ident is not None:
                            runtime._remove(ident,"worker")
                with closing(sqlite3.connect(root/"archive.sqlite")) as archive_db:
                    archive=BridgeArchive(archive_db)
                    launch=delivery(ledger,secret,client,invoke,admission=admission)
                    try:
                        summary=run(ledger,archive,launch)
                    except Exception:
                        print("Synthetic capture failed: secret_reads="+str(client.calls),flush=True)
                        raise
                    candidates=archive.candidates(store=STORE)
                    if (summary["state"]!="terminal-page-observed" or summary["observations"]!=23
                            or len(summary["pages"])!=3 or client.calls!=3
                            or [(p["page"],p["rows"]) for p in summary["pages"]]!=[(1,10),(2,10),(3,3)]
                            or [r["external_id"] for r in candidates]!=[str(i) for i in range(1000,1023)]
                            or any(r["simple_stock"]!=5 or r["base_price"]!="7000.25" for r in candidates)
                            or any(v in json.dumps(candidates) for v in (TOKEN,"private-canary","opaque-canary"))):
                        raise ValueError("Capture projection or archive mismatch")
                    try:
                        run(ledger,archive,launch)
                    except ValueError:
                        pass
                    else:raise ValueError("Capture replay unexpectedly allowed")
                    if client.calls!=3 or archive_db.execute("SELECT COUNT(*) FROM pages").fetchone()[0]!=3:
                        raise ValueError("Unexpected repeated capture")
                    if archive_db.execute("SELECT COUNT(*) FROM observations").fetchone()[0]!=23:
                        raise ValueError("Unexpected observation count")
                    for page in ledger.db.execute("SELECT raw,sha,rows,state FROM pages ORDER BY page"):
                        if page["state"]!="archived" or hashlib.sha256(page["raw"]).hexdigest()!=page["sha"]:
                            raise ValueError("Durable page digest mismatch")
                        if archive.ingest(page["raw"],"ci",datetime.now(timezone.utc))["inserted"]!=0:
                            raise ValueError("Archive deduplication mismatch")
                    if archive_db.execute("SELECT COUNT(*) FROM observations").fetchone()[0]!=23:
                        raise ValueError("Archive replay changed observations")
                print("Compact synthetic profile: 384 MiB DB + 320 MiB worker + 64 MiB proxy; no extra swap",flush=True)
                print("ProductsModel, private stdin, durable reservation, synthetic POST/TLS, 23 projected archived observations across offsets 0/10/20, terminal stop and replay denial PASS; provider calls zero",flush=True)
            finally:
                if binding is not None:
                    runtime=DockerRuntime(binding)
                    failures=[]
                    for action in (lambda:runtime.remove_fixed("proxy"),runtime.remove_workers,
                                   lambda:runtime.remove_fixed("database"),runtime.confirm_absent):
                        try:action()
                        except Exception:failures.append(1)
                    if failures:raise RuntimeError("Capture cleanup uncertain")
                else:
                    for ident in (proxy,db):
                        if ident and ID.fullmatch(ident):
                            call(["rm","-fv",ident],check=False)

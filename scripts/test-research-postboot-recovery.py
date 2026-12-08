"""Exact fixture ownership checks for the disposable real-Docker CI job."""
from dataclasses import asdict, replace
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import time

from intelligence.research_live_egress import EgressBinding
from intelligence.research_live_launcher import RuntimeBinding
from intelligence.research_live_recovery import persist_binding
from intelligence.research_live_shape import ShapePlan, ShapeDocker, network_args
from intelligence.research_live_stop import EmergencyStop, load_intent

STATE=Path("/var/lib/bakata-research/guarded-rehearsal")
EVIDENCE=STATE/"fixture-evidence.json"


def docker(*args, data=None):
    return subprocess.run(["/usr/bin/docker","--host","unix:///var/run/docker.sock",*args],
                          input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                          check=True,timeout=25).stdout.decode().strip()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path,data,mode=0o600,uid=0,gid=0):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode)
    with os.fdopen(fd,"wb") as out:
        out.write(data)
        os.fchown(out.fileno(),uid,gid)
        os.fchmod(out.fileno(),mode)
        out.flush()
        os.fsync(out.fileno())


def image(role):
    # Local inert root filesystem; no pulls and no executable payload.
    stream=io.BytesIO()
    with tarfile.open(fileobj=stream,mode="w") as archive:
        raw=("fixture-"+role).encode()
        entry=tarfile.TarInfo("fixture.txt")
        entry.size=len(raw)
        archive.addfile(entry,io.BytesIO(raw))
    return docker("import","--change",'CMD ["/never-executed"]',
                  "--change","LABEL bakata.ci.fixture="+role,"-",data=stream.getvalue())


def seed():
    assert not EVIDENCE.exists()
    boundary=load_intent(STATE/"stop")
    assert boundary.run=="pilot-1122334455667788"
    EmergencyStop(boundary).verify()
    assert not docker("container","ls","-aq")
    images=tuple(image(role) for role in ("worker","database","proxy"))
    root=STATE/"runs"/boundary.run
    root.parent.mkdir(mode=0o700)
    root.mkdir(mode=0o700)
    pki=root/"pki-fixture"
    pki.mkdir(mode=0o700)
    for name,gid,files in (("client",33,("ca.pem","client.pem","client.key")),
                           ("server",65534,("ca.pem","server.pem","server.key","client-sha256"))):
        dest=pki/name
        dest.mkdir(mode=0o750)
        os.chown(dest,0,gid)
        dest.chmod(0o750)
        for file in files:write(dest/file,b"synthetic inert fixture",0o440,gid=gid)
    write(root/"db-password",b"synthetic",0o400,33,33)
    write(root/"ledger.sqlite",b"opaque evidence sentinel",0o640,gid=33)
    plan=ShapePlan(boundary,"10.231.73.0/24","10.231.73.3","10.231.73.2",
                   int(time.time())+240,*images,root,pki/"client",guarded_proxy=True)
    data=asdict(plan)
    for key in ("root","client_pki"):data[key]=str(data[key])
    raw=json.dumps({"schema":"bakata-live-shape-denied-v1","plan":data},sort_keys=True,separators=(",",":")).encode()
    write(STATE/"shape-intent.json",raw)
    shape=ShapeDocker(plan)
    private=shape.create("network","private",network_args(plan,"private"))
    egress=shape.create("network","egress",network_args(plan,"egress"))
    # Published-runtime recovery checks exact immutable IDs, image and labels.
    # These stopped fixtures intentionally do not model real application mounts.
    def fixed(role,im):
        return docker("create","--pull=never","--network","none","--restart=no",
                      "--name",plan.run+"-"+role,*plan.label_args(role),im)
    db=fixed("database",images[1])
    proxy=fixed("proxy",images[2])
    foreign=docker("create","--pull=never","--network","none","--restart=no",
                   "--name","bakata-ci-unowned",images[0])
    foreign_net=docker("network","create","--internal","bakata-ci-unowned")
    binding=RuntimeBinding(plan.run,plan.until,images[0],db,images[1],proxy,images[2],
                           private,egress,root,pki/"client",hashlib.sha256(raw).hexdigest())
    persist_binding(STATE,binding)
    # Save exact good bytes; temporarily substitute the unrelated network ID
    # in a syntactically valid fixture binding. No production state involved.
    evidence={"owned":[db,proxy,private,egress],"foreign":[foreign,foreign_net],
              "good":(STATE/"current.json").read_text(),"ledger":digest(root/"ledger.sqlite"),
              "shape":digest(STATE/"shape-intent.json"),"stop":digest(STATE/"stop/current.json")}
    write(EVIDENCE,json.dumps(evidence).encode())
    print("POSTBOOT_FIXTURE_PUBLISHED",flush=True)


def load():
    return json.loads(EVIDENCE.read_text())


def inspect(kind,ident):
    result=json.loads(docker(kind,"inspect",ident))
    assert len(result)==1 and result[0]["Id"]==ident
    return result[0]


def inventory(kind):
    args=[kind,"ls","-q","--no-trunc"]
    if kind=="container":args.append("-a")
    return set(docker(*args).splitlines())


def assert_present(e):
    for ident in e["owned"][:2]+e["foreign"][:1]:
        assert inspect("container",ident)["State"]["Status"]=="created"
    for ident in e["owned"][2:]+e["foreign"][1:]:inspect("network",ident)
    EmergencyStop(load_intent(STATE/"stop")).verify()


def swap(good):
    e=load()
    assert_present(e)
    record=json.loads(e["good"])
    if not good:record["binding"]["egress_network"]=e["foreign"][1]
    payload=e["good"].encode() if good else json.dumps(record).encode()
    temp=STATE/"fixture-binding.tmp"
    write(temp,payload)
    os.replace(temp,STATE/"current.json")


def verify():
    e=load()
    containers=inventory("container")
    networks=inventory("network")
    assert not set(e["owned"][:2])&containers
    assert not set(e["owned"][2:])&networks
    assert inspect("container",e["foreign"][0])["State"]["Status"]=="created"
    inspect("network",e["foreign"][1])
    root=STATE/"runs"/"pilot-1122334455667788"
    assert not (root/"db-password").exists() and not (root/"pki-fixture").exists()
    assert digest(root/"ledger.sqlite")==e["ledger"]
    assert digest(STATE/"shape-intent.json")==e["shape"]
    assert digest(STATE/"stop/current.json")==e["stop"]
    assert (STATE/"current.json").read_text()==e["good"]
    EmergencyStop(load_intent(STATE/"stop")).verify()
    print("POSTBOOT_EXACT_OWNERSHIP_AND_EVIDENCE_PASS",flush=True)


if __name__=="__main__":
    if os.geteuid()!=0 or os.environ.get("GITHUB_ACTIONS")!="true" or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted":
        raise SystemExit("Disposable hosted runner required")
    command=sys.argv[1]
    if command=="seed":seed()
    elif command=="bad":swap(False)
    elif command=="good":swap(True)
    elif command=="present":assert_present(load());print("POSTBOOT_REJECTED_DRIFT_WITHOUT_REMOVAL",flush=True)
    elif command=="verify":verify()
    else:raise ValueError("Unknown fixture operation")

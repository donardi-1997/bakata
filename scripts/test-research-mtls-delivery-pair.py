"""Hosted CI: deliver via stdin under separate UIDs, seal, test real TLS.

Only an inherited AF_UNIX socketpair is used for transport. No listener, DNS,
supplier, AWS, or real token. Trusted root orchestrates the disposable lab.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch

from research_mtls_local import fixture_packages,PROXY_UID,WORKER_UID

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"services/intelligence"))
from intelligence.research_mtls_package import SCHEMA,sha
from intelligence.research_mtls_pair import pair_descriptors
from research_credential_lifecycle import Lifecycle
from intelligence.research_fixture_secret_versions import load_version,pair_bindings

ENV={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"}

# Child checks actual identity, permissions and capability state, then uses
# only the materialized role's files. No private bytes in args or output.
CHILD=r'''
import hashlib,hmac,os,pathlib,socket,ssl,sys,time
sys.path.insert(0,sys.argv[1])
from intelligence.research_proxy_auth import server_context
own,other=map(pathlib.Path,sys.argv[2:4])
role,uid,fd,until,mode,raw_package,proxy_pin=sys.argv[4:]
uid,fd,until=int(uid),int(fd),int(until)
package=__import__("json").loads(raw_package) if raw_package else None
assert os.getuid()==os.geteuid()==os.getgid()==os.getegid()==uid
assert not os.getgroups()
status=pathlib.Path("/proc/self/status").read_text()
for name in ("CapInh","CapPrm","CapEff","CapBnd","CapAmb"):
    assert int(next(x.split(":")[1] for x in status.splitlines() if x.startswith(name+":")),16)==0
assert "NoNewPrivs:\t1" in status
for name in ("ca.pem","leaf.pem","leaf.key","peer.txt"):
    assert (own/name).read_bytes()
    try: (other/name).read_bytes()
    except PermissionError: pass
    else: raise AssertionError("Cross-role read")
try: (own/"leaf.key").open("ab")
except PermissionError: pass
else: raise AssertionError("Own bundle writable")
try: (own/"new").touch()
except PermissionError: pass
else: raise AssertionError("Own directory writable")
assert time.time()<until
peer=(own/"peer.txt").read_text().strip()
if role=="proxy":
    ctx=server_context(cert=str(own/"leaf.pem"),key=str(own/"leaf.key"),ca=str(own/"ca.pem"))
    ctx.verify_flags|=ssl.VERIFY_X509_STRICT
else:
    if mode=="no-cert":
        ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version=ssl.TLSVersion.TLSv1_2
        ctx.verify_flags|=ssl.VERIFY_X509_STRICT
        ctx.load_verify_locations(cafile=str(own/"ca.pem"))
    else:
        from intelligence.research_worker_aws_bootstrap import client_context,verify_proxy_pin
        ctx,peer=client_context(own.parent,package,now=int(time.time()))
    if mode=="wrong-name": peer="wrong.invalid"
try:
    with socket.socket(fileno=fd) as sock:
        assert sock.family==socket.AF_UNIX
        sock.settimeout(5)
        with ctx.wrap_socket(sock,server_side=role=="proxy",
                             server_hostname=None if role=="proxy" else peer) as tls:
            if role=="proxy":
                cert=tls.getpeercert(binary_form=True)
                if not cert or not hmac.compare_digest(hashlib.sha256(cert).hexdigest(),peer):
                    print("pin-denied",flush=True)
                    sys.exit(0)
                assert time.time()<until
                if tls.recv(32)!=b"fixture-probe":
                    raise ValueError("unexpected fixture message")
                tls.sendall(b"fixture-ok")
            else:
                if mode!="no-cert":
                    from intelligence.research_worker_aws_bootstrap import verify_proxy_pin
                    verify_proxy_pin(tls,proxy_pin)
                tls.sendall(b"fixture-probe")
                if tls.recv(32)!=b"fixture-ok":
                    raise ValueError("fixture not accepted")
            print("accepted",flush=True)
except (OSError,ValueError):
    print("denied",flush=True)
'''


def as_role(uid):
    return ["setpriv",f"--reuid={uid}",f"--regid={uid}","--clear-groups",
            "--no-new-privs","--bounding-set=-all","--inh-caps=-all","--ambient-caps=-all"]


def describe(root,role,run,until):
    f={p.name:p.read_text() for p in (root/role).iterdir()}
    d=dict(schema=SCHEMA,run=run,role=role,until=until,
        ca_sha256=sha(ssl.PEM_cert_to_DER_cert(f["ca.pem"])),
        leaf_sha256=sha(ssl.PEM_cert_to_DER_cert(f["leaf.pem"])),peer=f["peer.txt"].strip())
    e=dict(schema=SCHEMA,run=run,role=role,until=until,files=f)
    return d,e


def version_binding(d):
    return {"descriptor":d,"secret_id":"fixture-secret/"+d["run"]+"/"+d["role"],
            "version":uuid.uuid4().hex}


class FixtureReader:
    """Offline role-scoped fake, not an IAM or Secrets Manager simulator."""
    def __init__(self,b,e):
        self.b=b
        self.raw=json.dumps(e,separators=(",",":")).encode()
        self.calls=0
        self.current=b["version"]

    def __call__(self,*,secret_id,version,stage):
        self.calls+=1
        if (secret_id,version,stage)!=(self.b["secret_id"],self.current,"AWSCURRENT"):
            raise ValueError("Synthetic reader denied")
        return {"secret_id":secret_id,"version":version,"stages":["AWSCURRENT"],"envelope":self.raw}


class DeliveryPairTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(os.getuid(),0)
        self.tmp=tempfile.TemporaryDirectory(prefix="bakata-delivery-")
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.root.chmod(0o711)
        self.package=self.root/"package"
        shutil.copytree(ROOT/"services/intelligence/intelligence",self.package/"intelligence",
                        ignore=shutil.ignore_patterns("__pycache__"))
        for p in self.package.rglob("*"): p.chmod(0o755 if p.is_dir() else 0o644)
        self.package.chmod(0o755)
        self.until=int(time.time())+300

    def deliver(self,label,uid,d,e,*,lifecycle=None,base=None,raw=None):
        dest=(self.root if base is None else base)/label
        dest.mkdir(mode=0o700)
        os.chown(dest,uid,uid)
        args=as_role(uid)+[sys.executable,"-I","-c",
            "import sys;sys.path.insert(0,sys.argv.pop(1));from intelligence.research_mtls_package import main;main()",
            str(self.package),"--root",str(dest)]
        for k in ("run","role","until","ca_sha256","leaf_sha256","peer"):
            args+=["--"+k.replace("_","-"),str(d[k])]
        spawn=subprocess.Popen if lifecycle is None else lifecycle.spawn
        p=spawn(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=ENV)
        try:
            out,err=p.communicate(input=json.dumps(e,separators=(",",":")).encode() if raw is None else raw,timeout=20)
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate(timeout=5)
        self.assertEqual(p.returncode,0,"Role initializer failed")
        self.assertEqual(err,b"")
        self.assertEqual(json.loads(out)["state"],"ready")
        self.assertNotIn(b"PRIVATE KEY",out)
        # The trusted orchestrator seals the materialized bundle for the app.
        # Initializer identity and application identity are the same UID in
        # this rehearsal, but the app cannot modify root-owned final files.
        b=dest/"bundle"
        for f in b.iterdir():
            os.chown(f,0,uid)
            f.chmod(0o440)
        os.chown(b,0,uid)
        b.chmod(0o550)
        os.chown(dest/".claimed",0,0)
        (dest/".claimed").chmod(0o400)
        os.chown(dest,0,uid)
        dest.chmod(0o750)
        return b

    def issue(self,run,*,wrong_pin=False,lifecycle=None,base=None):
        with fixture_packages(run,self.until) as source:
            pd,pe=describe(source,"proxy",run,self.until)
            wd,we=describe(source,"worker",run,self.until)
            pair_descriptors(pd,wd,now=int(time.time()))
            if wrong_pin:
                # Negative fixture only: the admission gate rejects this pair,
                # then separately demonstrate runtime pin denial.
                pd=dict(pd,peer="0"*64)
                pe=dict(pe,files=dict(pe["files"],**{"peer.txt":"0"*64+"\n"}))
                with self.assertRaises(ValueError): pair_descriptors(pd,wd,now=int(time.time()))
            pr=wr=None
            if lifecycle is not None:
                pb,wb=version_binding(pd),version_binding(wd)
                lifecycle.pin_versions(pb,wb)
                pr=lifecycle.read_version("proxy",FixtureReader(pb,pe))
                wr=lifecycle.read_version("worker",FixtureReader(wb,we))
            proxy=self.deliver(run+"-proxy",PROXY_UID,pd,pe,lifecycle=lifecycle,base=base,raw=pr)
            worker=self.deliver(run+"-worker",WORKER_UID,wd,we,lifecycle=lifecycle,base=base,raw=wr)
        self.assertFalse(source.exists())
        return proxy,worker,pd,wd

    def probe(self,proxy,worker,proxy_descriptor,worker_descriptor,*,mode="normal",lifecycle=None):
        children=[]
        spawn=subprocess.Popen if lifecycle is None else lifecycle.spawn
        # Create the actual single duplex channel, no network listener.
        a,b=socket.socketpair(socket.AF_UNIX,socket.SOCK_STREAM)
        try:
            for own,other,role,uid,sock in ((proxy,worker,"proxy",PROXY_UID,a),
                                            (worker,proxy,"worker",WORKER_UID,b)):
                args=as_role(uid)+[sys.executable,"-I","-c",CHILD,str(self.package),str(own),str(other),
                                   role,str(uid),str(sock.fileno()),str(self.until),mode,
                                   json.dumps(worker_descriptor,separators=(",",":")) if role=="worker" else "",
                                   proxy_descriptor["leaf_sha256"]]
                children.append(spawn(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE,pass_fds=(sock.fileno(),),env=ENV))
            a.close()
            b.close()
            result=[]
            for p in children:
                out,err=p.communicate(timeout=12)
                self.assertEqual(p.returncode,0,"TLS/identity process failed")
                self.assertEqual(err,b"")
                status=out.decode().strip()
                self.assertIn(status,("accepted","denied","pin-denied"))
                result.append(status)
            return result
        finally:
            a.close()
            b.close()
            for p in children:
                if p.poll() is None: p.kill()
                p.communicate(timeout=5)

    def test_valid_pair_materialized_then_real_tls(self):
        p,w,pd,wd=self.issue("fixture-delivery-a")
        self.assertEqual(self.probe(p,w,pd,wd),["accepted","accepted"])

    def test_cross_run_and_client_identity_denied(self):
        p,w,pd,wd=self.issue("fixture-delivery-a")
        p2,w2,pd2,wd2=self.issue("fixture-delivery-b")
        for other in (dict(wd2,run=pd["run"]),dict(wd,until=wd["until"]-1),dict(wd,leaf_sha256=pd["leaf_sha256"])):
            with self.assertRaises(ValueError): pair_descriptors(pd,other,now=int(time.time()))
        self.assertEqual(self.probe(p,w2,pd2,wd2),["denied","denied"])
        for mode in ("wrong-name","no-cert"):
            result=self.probe(p,w,pd,wd,mode=mode)
            self.assertNotIn("accepted",result)

    def test_runtime_pin_denial(self):
        p,w,pd,wd=self.issue("fixture-delivery-pin",wrong_pin=True)
        self.assertEqual(self.probe(p,w,pd,wd),["pin-denied","denied"])


    def lifecycle(self):
        root=self.root/"lifecycle"
        root.mkdir(mode=0o700)
        g=Lifecycle.initialize(root)
        self.addCleanup(g.close)
        return g

    def test_lifecycle_real_pair_cleanup_and_reuse_denied(self):
        g=self.lifecycle()
        run="fixture-lifecycle"
        base=g.claim(run,self.until)
        p,w,pd,wd=self.issue(run,lifecycle=g,base=base)
        self.assertEqual(self.probe(p,w,pd,wd,lifecycle=g),["accepted","accepted"])
        with self.assertRaises(ValueError): g.claim("fixture-other",self.until)
        self.assertEqual(g.revoke()["state"],"closed")
        self.assertFalse(base.exists())
        for uid,b in ((PROXY_UID,p),(WORKER_UID,w)):
            probe=as_role(uid)+[sys.executable,"-I","-c",
                "import pathlib,sys;sys.exit(1 if pathlib.Path(sys.argv[1]).exists() else 0)",str(b/"leaf.key")]
            self.assertEqual(subprocess.run(probe,env=ENV,timeout=5).returncode,0)
        with self.assertRaises(ValueError): g.claim(run,self.until)
        g.claim("fixture-next",self.until)
        self.assertEqual(g.revoke()["state"],"closed")

    def test_cleanup_failure_blocks_even_after_reopen(self):
        g=self.lifecycle()
        base=g.claim("fixture-partial",self.until)
        with fixture_packages("fixture-partial",self.until) as source:
            d,e=describe(source,"proxy","fixture-partial",self.until)
            p=self.deliver("proxy",PROXY_UID,d,e,lifecycle=g,base=base)
        child=g.spawn([sys.executable,"-I","-c","import time;time.sleep(60)"],
                      stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=ENV)
        try:
            with patch("research_credential_lifecycle.shutil.rmtree",side_effect=OSError("fixture cleanup failure")):
                with self.assertRaises(OSError): g.revoke()
            self.assertIsNotNone(child.poll())
            self.assertEqual(g.status()["state"],"cleanup-required")
            self.assertTrue(p.exists())
            self.assertEqual(base.stat().st_mode&0o777,0o700)
            with closing(Lifecycle(g.root)) as other:
                with self.assertRaises(ValueError): other.claim("fixture-next",self.until)
                with self.assertRaises(ValueError): other.revoke()
            access=as_role(PROXY_UID)+[sys.executable,"-I","-c",
                "import pathlib,sys;pathlib.Path(sys.argv[1]).read_bytes()",str(p/"leaf.key")]
            self.assertNotEqual(subprocess.run(access,env=ENV,capture_output=True,timeout=5).returncode,0)
        finally:
            if child.poll() is None: child.kill()
            child.communicate(timeout=5)

    def test_supervisor_crash_leaves_durable_claim(self):
        g=self.lifecycle()
        code="import os,sys;from research_credential_lifecycle import Lifecycle;g=Lifecycle(sys.argv[1]);g.claim('fixture-crash',int(sys.argv[2]));os._exit(87)"
        env=dict(ENV,PYTHONPATH=str(ROOT/"scripts")+":"+str(ROOT/"services/intelligence"))
        child=subprocess.run([sys.executable,"-c",code,str(g.root),str(self.until)],env=env,timeout=10)
        self.assertEqual(child.returncode,87)
        self.assertEqual(g.status()["state"],"claimed")
        with closing(Lifecycle(g.root)) as other:
            with self.assertRaises(ValueError): other.claim("fixture-next",self.until)
            with self.assertRaises(ValueError): other.revoke()


    def test_pinned_version_rotation_and_single_read(self):
        g=self.lifecycle()
        run="fixture-version"
        g.claim(run,self.until)
        with fixture_packages(run,self.until) as source:
            pd,pe=describe(source,"proxy",run,self.until)
            wd,we=describe(source,"worker",run,self.until)
            pb,wb=version_binding(pd),version_binding(wd)
            g.pin_versions(pb,wb)
            with self.assertRaises(ValueError): g.pin_versions(pb,wb)
            reader=FixtureReader(pb,pe)
            reader.current=uuid.uuid4().hex
            with self.assertRaisesRegex(ValueError,"no retry"): g.read_version("proxy",reader)
            reader.current=pb["version"]
            with self.assertRaises(ValueError): g.read_version("proxy",reader)
            self.assertEqual(reader.calls,1)
            worker=FixtureReader(wb,we)
            self.assertEqual(g.read_version("worker",worker),worker.raw)
            with self.assertRaises(ValueError): g.read_version("worker",worker)
            self.assertEqual(worker.calls,1)
            # No private material written to persistent registry.
            for _,_,payload in g.r.db.execute("SELECT * FROM ledger"):
                self.assertNotIn("PRIVATE KEY",payload)
                self.assertNotIn("envelope",payload)
        g.revoke()
        with self.assertRaises(ValueError): g.read_version("proxy",reader)

    def test_cross_role_cross_run_and_expired_version_denied(self):
        run="fixture-version-a"
        with fixture_packages(run,self.until) as source:
            pd,pe=describe(source,"proxy",run,self.until)
            wd,we=describe(source,"worker",run,self.until)
            pb,wb=version_binding(pd),version_binding(wd)
            other=FixtureReader(wb,we)
            with self.assertRaisesRegex(ValueError,"no retry"): load_version(other,pb,now=int(time.time()))
            self.assertEqual(other.calls,1)
            reader=FixtureReader(pb,pe)
            with self.assertRaises(ValueError): load_version(reader,pb,now=self.until)
            self.assertEqual(reader.calls,0)
            with self.assertRaises(ValueError): pair_bindings(pb,dict(wb,secret_id=pb["secret_id"]),now=int(time.time()))
            with self.assertRaises(ValueError): pair_bindings(pb,dict(wb,version=pb["version"]),now=int(time.time()))
            with fixture_packages("fixture-version-b",self.until) as source2:
                d,e=describe(source2,"worker","fixture-version-b",self.until)
                with self.assertRaises(ValueError): pair_bindings(pb,version_binding(d),now=int(time.time()))

    def test_wrong_response_identity_stage_and_envelope(self):
        run="fixture-version-response"
        with fixture_packages(run,self.until) as source:
            pd,pe=describe(source,"proxy",run,self.until)
            wd,we=describe(source,"worker",run,self.until)
            pb=version_binding(pd)
            reader=FixtureReader(pb,pe)
            valid=reader(secret_id=pb["secret_id"],version=pb["version"],stage="AWSCURRENT")
            for bad in (dict(valid,version="0"*32),dict(valid,secret_id="fixture-secret/other/proxy"),
                        dict(valid,stages=["AWSPREVIOUS"]),dict(valid,stages="AWSCURRENT"),
                        dict(valid,envelope=json.dumps(we).encode()),dict(valid,extra="unexpected")):
                calls=[]
                def read(**kwargs):
                    calls.append(kwargs)
                    return bad
                with self.assertRaisesRegex(ValueError,"no retry"): load_version(read,pb,now=int(time.time()))
                self.assertEqual(calls,[{"secret_id":pb["secret_id"],"version":pb["version"],"stage":"AWSCURRENT"}])


if __name__=="__main__": unittest.main()

"""Real OpenSSL fixture materialization and refusal tests on disposable CI."""
import copy
import hashlib
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import time
import unittest

from research_mtls_local import fixture_packages

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"services/intelligence"))
from intelligence.research_mtls_package import SCHEMA,materialize,parse,sha,MAX_RAW


def bundle(root,role,run,until):
    f={p.name:p.read_text() for p in (root/role).iterdir()}
    desc=dict(schema=SCHEMA,run=run,role=role,until=until,
        ca_sha256=sha(ssl.PEM_cert_to_DER_cert(f["ca.pem"])),
        leaf_sha256=sha(ssl.PEM_cert_to_DER_cert(f["leaf.pem"])),peer=f["peer.txt"].strip())
    env=dict(schema=SCHEMA,run=run,role=role,until=until,files=f)
    return desc,env


def raw(e): return json.dumps(e,separators=(",",":")).encode()


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.run="fixture-package-test"
        self.until=int(time.time())+300
        ctx=fixture_packages(self.run,self.until)
        self.pki=ctx.__enter__()
        self.addCleanup(ctx.__exit__,None,None,None)
        self.proxy,self.pe=bundle(self.pki,"proxy",self.run,self.until)
        self.worker,self.we=bundle(self.pki,"worker",self.run,self.until)

    def output(self,name):
        p=self.root/name
        p.mkdir(mode=0o700)
        return p

    def test_real_initializer_stdin_and_exact_files(self):
        for d,e in ((self.proxy,self.pe),(self.worker,self.we)):
            dest=self.output(d["role"])
            args=[sys.executable,"-m","intelligence.research_mtls_package","--root",str(dest)]
            for k in ("run","role","until","ca_sha256","leaf_sha256","peer"):
                args+=["--"+k.replace("_","-"),str(d[k])]
            p=subprocess.run(args,input=raw(e),capture_output=True,timeout=20,
                env={"PATH":"/usr/bin:/bin","PYTHONPATH":str(ROOT/"services/intelligence")})
            self.assertEqual(p.returncode,0,"initializer rejected valid fixture")
            self.assertEqual(json.loads(p.stdout)["state"],"ready")
            self.assertEqual(p.stderr,b"")
            self.assertNotIn(b"PRIVATE KEY",p.stdout)
            self.assertEqual({x.name for x in (dest/"bundle").iterdir()},set(e["files"]))
            for k,v in e["files"].items():
                q=dest/"bundle"/k
                self.assertEqual(q.read_text(),v)
                self.assertEqual(q.stat().st_mode&0o777,0o400)
            self.assertEqual((dest/"bundle").stat().st_mode&0o777,0o500)
            with self.assertRaises(ValueError): materialize(raw(e),d,dest)

    def test_wrong_role_run_hash_peer_expiry_and_shape(self):
        for i,mut in enumerate((
            dict(self.pe,role="worker"),dict(self.pe,run="fixture-other"),
            dict(self.pe,until=self.until+1),dict(self.pe,extra="secret"),
            dict(self.pe,files=dict(self.pe["files"],**{"leaf.pem":self.we["files"]["leaf.pem"]})),
            dict(self.pe,files=dict(self.pe["files"],**{"peer.txt":"0"*64+"\n"})),
        )):
            dest=self.output(str(i))
            with self.assertRaises(ValueError): materialize(raw(mut),self.proxy,dest)
            self.assertEqual(list(dest.iterdir()),[])
        with self.assertRaises(ValueError): parse(b"x"*(MAX_RAW+1),self.proxy,now=int(time.time()))
        with self.assertRaises(ValueError): parse(raw(self.pe),self.proxy,now=self.until-10)
        with self.assertRaises(ValueError): parse(raw(self.we),self.proxy,now=int(time.time()))

    def test_wrong_private_key_claims_but_never_publishes(self):
        e=dict(self.pe,files=dict(self.pe["files"],**{"leaf.key":self.we["files"]["leaf.key"]}))
        dest=self.output("wrong-key")
        with self.assertRaises((ValueError,ssl.SSLError)): materialize(raw(e),self.proxy,dest)
        self.assertEqual({x.name for x in dest.iterdir()},{".claimed"})
        with self.assertRaises(ValueError): materialize(raw(self.pe),self.proxy,dest)

    def test_wrong_eku_even_when_hash_matches(self):
        e=dict(self.we,role="proxy",files=dict(self.we["files"],**{"peer.txt":self.proxy["peer"]+"\n"}))
        d=dict(self.proxy,leaf_sha256=self.worker["leaf_sha256"])
        dest=self.output("wrong-eku")
        with self.assertRaises(ValueError): materialize(raw(e),d,dest)
        self.assertFalse((dest/"bundle").exists())

    def test_wrong_certificate_expiry_even_with_matching_scope(self):
        d=dict(self.proxy,until=self.until-20)
        e=dict(self.pe,until=self.until-20)
        dest=self.output("wrong-expiry")
        with self.assertRaisesRegex(ValueError,"expiry mismatch"): materialize(raw(e),d,dest)
        self.assertFalse((dest/"bundle").exists())

    def test_symlink_destination(self):
        dest=self.output("real")
        link=self.root/"link"
        link.symlink_to(dest,target_is_directory=True)
        with self.assertRaises(ValueError): materialize(raw(self.pe),self.proxy,link)
        self.assertEqual(list(dest.iterdir()),[])

    def tearDown(self):
        # Test owner can remove read-only directories; not a secure erase.
        for p in self.root.glob("*/bundle"): p.chmod(0o700)


if __name__=="__main__": unittest.main()

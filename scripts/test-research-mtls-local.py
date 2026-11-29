import hashlib
import os
from pathlib import Path
import ssl
import subprocess
import sys
import time
import unittest

from research_mtls_local import fixture_packages, PROXY_UID, WORKER_UID

# This child runs with real Linux UID/GID and no capabilities. It receives paths,
# not private key material. Failure output is intentionally generic.
CHECK = r'''
import hashlib, os, pathlib, ssl, sys
own, other, uid, now = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
assert os.getuid() == os.geteuid() == os.getgid() == os.getegid() == uid
assert os.getgroups() == []
status = pathlib.Path('/proc/self/status').read_text()
for name in ('CapInh','CapPrm','CapEff','CapBnd','CapAmb'):
    assert int(next(x.split(':')[1] for x in status.splitlines() if x.startswith(name+':')),16)==0
assert 'NoNewPrivs:\t1' in status
for file in ('leaf.key','leaf.pem','ca.pem','peer.txt'):
    assert (own/file).read_bytes()
    try: (other/file).read_bytes()
    except PermissionError: pass
    else: raise AssertionError('cross access')
try: (own/'leaf.key').write_bytes(b'bad')
except PermissionError: pass
else: raise AssertionError('write access')
try: (own/'new').touch()
except PermissionError: pass
else: raise AssertionError('directory write access')
ctx=ssl.create_default_context(ssl.Purpose.SERVER_AUTH if uid==61002 else ssl.Purpose.CLIENT_AUTH,cafile=str(own/'ca.pem'))
ctx.verify_flags |= ssl.VERIFY_X509_STRICT
ctx.load_cert_chain(str(own/'leaf.pem'),str(own/'leaf.key'))
cert=ssl._ssl._test_decode_cert(str(own/'leaf.pem'))
assert now <= ssl.cert_time_to_seconds(cert['notAfter']) <= now+300
'''

def child(own, other, uid, now):
    return subprocess.run(['setpriv',f'--reuid={uid}',f'--regid={uid}','--clear-groups','--no-new-privs',
        '--bounding-set=-all','--inh-caps=-all','--ambient-caps=-all',sys.executable,'-I','-c',CHECK,
        str(own),str(other),str(uid),str(now)],capture_output=True,timeout=10)

class LocalTests(unittest.TestCase):
    def test_real_separation_and_cleanup(self):
        now=int(time.time())
        with fixture_packages('fixture-local-test',now+300) as root:
            proxy,worker=root/'proxy',root/'worker'
            for own,other,uid in ((proxy,worker,PROXY_UID),(worker,proxy,WORKER_UID)):
                self.assertEqual(child(own,other,uid,now).returncode,0,'identity/permissions/key check failed')
            self.assertEqual({p.name for p in root.iterdir()},{'proxy','worker'})
            cert=ssl.PEM_cert_to_DER_cert((worker/'leaf.pem').read_text())
            self.assertEqual((proxy/'peer.txt').read_text().strip(),hashlib.sha256(cert).hexdigest())
            self.assertEqual((worker/'peer.txt').read_text().strip(),'proxy.fixture-local-test.invalid')
            for role,purpose in ((proxy,'sslserver'),(worker,'sslclient')):
                self.assertEqual(subprocess.run(['openssl','verify','-x509_strict','-purpose',purpose,'-CAfile',str(role/'ca.pem'),str(role/'leaf.pem')],capture_output=True).returncode,0)
            self.assertEqual(subprocess.run(['openssl','verify','-x509_strict','-verify_hostname','proxy.fixture-local-test.invalid','-CAfile',str(proxy/'ca.pem'),str(proxy/'leaf.pem')],capture_output=True).returncode,0)
            self.assertNotEqual(subprocess.run(['openssl','verify','-verify_hostname','wrong.invalid','-CAfile',str(proxy/'ca.pem'),str(proxy/'leaf.pem')],capture_output=True).returncode,0)
        self.assertFalse(root.exists())

    def test_refuses_bad_scope_and_cleans_on_exception(self):
        for run,until in [('pilot-live',int(time.time())+300),('fixture-local-test',int(time.time())-1),('fixture-local-test',int(time.time())+1801)]:
            with self.assertRaises(ValueError):
                with fixture_packages(run,until): pass
        with self.assertRaisesRegex(RuntimeError,'synthetic'):
            with fixture_packages('fixture-local-test',int(time.time())+300) as root:
                raise RuntimeError('synthetic')
        self.assertFalse(root.exists())

if __name__=='__main__': unittest.main()

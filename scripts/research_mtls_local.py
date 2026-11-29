"""Linux-only synthetic PKI rehearsal. Never used by a task or AWS handler."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time

PROXY_UID, WORKER_UID = 61001, 61002


def _openssl(cwd, *args):
    result = subprocess.run(['openssl', *args], cwd=cwd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    if result.returncode:
        raise ValueError('Synthetic certificate issuance failed')


@contextmanager
def fixture_packages(run, until):
    """Root-owned private scratch space; no secrets leave this context.

    Only run in a dedicated disposable Linux environment. The issuer/root is
    trusted. Numeric groups must not be shared with other local processes.
    """
    now = int(time.time())
    if (not isinstance(run, str) or not re.fullmatch(r'fixture-[a-z0-9-]{1,40}', run)
            or type(until) is not int or not now+60 <= until <= now+1800):
        raise ValueError('Explicit bounded synthetic run required')
    if sys.platform != 'linux' or os.geteuid() != 0 or os.getuid() != 0:
        raise ValueError('Dedicated Linux root rehearsal required')
    for uid in (PROXY_UID, WORKER_UID):
        import pwd, grp
        for lookup in (pwd.getpwuid, grp.getgrgid):
            try: lookup(uid)
            except KeyError: pass
            else: raise ValueError('Fixture identity already assigned')
    name = 'proxy.'+run+'.invalid'
    end = datetime.fromtimestamp(until, timezone.utc).strftime('%Y%m%d%H%M%SZ')
    start = datetime.fromtimestamp(now-5, timezone.utc).strftime('%Y%m%d%H%M%SZ')
    with tempfile.TemporaryDirectory(prefix='bakata-mtls-', dir='/tmp') as directory:
        root=Path(directory)
        issuer=root/'issuer'
        issuer.mkdir(mode=0o700)
        (issuer/'index').touch(mode=0o600)
        (issuer/'serial').write_text('1000\n')
        (issuer/'newcerts').mkdir(mode=0o700)
        config='''[ca]
default_ca=local
[local]
database=index
serial=serial
new_certs_dir=newcerts
certificate=ca.pem
private_key=ca.key
default_md=sha256
policy=policy
[policy]
commonName=supplied
[req]
distinguished_name=dn
[dn]
[ca_ext]
basicConstraints=critical,CA:TRUE,pathlen:0
keyUsage=critical,keyCertSign,cRLSign
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid:always
[server]
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid:always
subjectAltName=DNS:'''+name+'''
[client]
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=clientAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid:always
'''
        (issuer/'openssl.cnf').write_text(config)
        _openssl(issuer,'req','-new','-newkey','ec','-pkeyopt','ec_paramgen_curve:prime256v1','-nodes',
                 '-keyout','ca.key','-out','ca.csr','-subj','/CN='+run+' CA','-config','openssl.cnf')
        # Self-sign with the same exact expiry as the leaves; no one-day CA.
        _openssl(issuer,'ca','-selfsign','-batch','-config','openssl.cnf','-keyfile','ca.key',
                 '-in','ca.csr','-out','ca.pem','-notext','-extensions','ca_ext','-startdate',start,'-enddate',end)
        for role, purpose, uid, cn in (('proxy','server',PROXY_UID,name),('worker','client',WORKER_UID,run+' worker')):
            dest=root/role
            dest.mkdir(mode=0o700)
            _openssl(issuer,'req','-new','-newkey','ec','-pkeyopt','ec_paramgen_curve:prime256v1','-nodes',
                     '-keyout',role+'.key','-out',role+'.csr','-subj','/CN='+cn,'-config','openssl.cnf')
            _openssl(issuer,'ca','-batch','-config','openssl.cnf','-in',role+'.csr','-out',role+'.pem',
                     '-notext','-extensions',purpose,'-startdate',start,'-enddate',end)
            for src,dst in ((role+'.key','leaf.key'),(role+'.pem','leaf.pem'),('ca.pem','ca.pem')):
                shutil.copyfile(issuer/src,dest/dst)
        der=ssl.PEM_cert_to_DER_cert((root/'worker'/'leaf.pem').read_text())
        (root/'proxy'/'peer.txt').write_text(hashlib.sha256(der).hexdigest()+'\n')
        (root/'worker'/'peer.txt').write_text(name+'\n')
        # CA key, CSRs, issuer copies removed before exposing any role directory.
        shutil.rmtree(issuer)
        for role,uid in (('proxy',PROXY_UID),('worker',WORKER_UID)):
            dest=root/role
            for path in dest.iterdir():
                os.chown(path,0,uid)
                path.chmod(0o440)
            os.chown(dest,0,uid)
            dest.chmod(0o750)
        if int(time.time()) >= until-30:
            raise ValueError('Synthetic credentials expired during issuance')
        root.chmod(0o711)
        try:
            yield root
        finally:
            root.chmod(0o700)

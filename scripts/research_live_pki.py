"""Short-lived private pilot PKI, local trusted controller only.

No provider access. Fresh directory, exact UTC expiry, separate role mounts.
The CA private key is never mounted. This is not a host/namespace boundary.
"""
from contextlib import contextmanager
from datetime import datetime,timezone
import hashlib
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import tempfile
import time

CLIENT_UID=33
PROXY_UID=65534


def openssl(cwd,*args):
    result=subprocess.run(["openssl",*args],cwd=cwd,stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15)
    if result.returncode:
        raise ValueError("Pilot certificate issuance failed")


@contextmanager
def packages(parent,run,until):
    now=int(time.time())
    parent=Path(parent)
    if (os.geteuid()!=0 or not parent.is_absolute() or parent.is_symlink()
            or not parent.is_dir() or parent.stat().st_uid!=0 or parent.stat().st_mode&0o077
            or not re.fullmatch(r"pilot-[A-Za-z0-9_-]{1,58}",run)
            or type(until) is not int or not now+60<=until<=now+1800):
        raise ValueError("Private bounded pilot PKI required")
    start=datetime.fromtimestamp(now-5,timezone.utc).strftime("%Y%m%d%H%M%SZ")
    end=datetime.fromtimestamp(until,timezone.utc).strftime("%Y%m%d%H%M%SZ")
    with tempfile.TemporaryDirectory(prefix="pki-",dir=parent) as name:
        root=Path(name)
        issuer=root/"issuer";issuer.mkdir(mode=0o700)
        (issuer/"index").touch(mode=0o600)
        (issuer/"serial").write_text("1000\n")
        (issuer/"newcerts").mkdir(mode=0o700)
        (issuer/"openssl.cnf").write_text("""[ca]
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
subjectAltName=DNS:proxy.research.invalid
[client]
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=clientAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid:always
""")
        openssl(issuer,"req","-new","-newkey","ec","-pkeyopt","ec_paramgen_curve:prime256v1","-nodes",
                "-keyout","ca.key","-out","ca.csr","-subj","/CN="+run+" CA","-config","openssl.cnf")
        openssl(issuer,"ca","-selfsign","-batch","-config","openssl.cnf","-keyfile","ca.key",
                "-in","ca.csr","-out","ca.pem","-notext","-extensions","ca_ext","-startdate",start,"-enddate",end)
        for role,uid,cn in (("server",PROXY_UID,"proxy.research.invalid"),("client",CLIENT_UID,run+" worker")):
            dest=root/role;dest.mkdir(mode=0o700)
            openssl(issuer,"req","-new","-newkey","ec","-pkeyopt","ec_paramgen_curve:prime256v1","-nodes",
                    "-keyout",role+".key","-out",role+".csr","-subj","/CN="+cn,"-config","openssl.cnf")
            openssl(issuer,"ca","-batch","-config","openssl.cnf","-in",role+".csr",
                    "-out",role+".pem","-notext","-extensions",role,"-startdate",start,"-enddate",end)
            for file in ("ca.pem",role+".pem",role+".key"):
                shutil.copyfile(issuer/file,dest/file)
        der=ssl.PEM_cert_to_DER_cert((root/"client"/"client.pem").read_text())
        (root/"server"/"client-sha256").write_text(hashlib.sha256(der).hexdigest()+"\n")
        shutil.rmtree(issuer)
        for role,uid in (("server",PROXY_UID),("client",CLIENT_UID)):
            dest=root/role
            for file in dest.iterdir():
                os.chown(file,0,uid);file.chmod(0o440)
            os.chown(dest,0,uid);dest.chmod(0o750)
        if int(time.time())>=until-30:
            raise ValueError("Pilot PKI expired during issuance")
        yield root

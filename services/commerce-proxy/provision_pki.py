"""Prepare a NEW commercial proxy PKI bundle; never install or enable it."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess

HOST = "bakata-commerce-proxy"


def openssl(*args, input_text=None):
    return subprocess.run(["openssl", *map(str, args)], input=input_text,
                          text=True, capture_output=True, check=True, timeout=60).stdout.strip()


def restrict(path, gid, mode):
    os.chown(path, 0, gid)
    os.chmod(path, mode)


def provision(root, proxy_gid, wp_gid, ca_days=365, leaf_days=90):
    if os.geteuid() != 0:
        raise ValueError("run as root in dedicated custody")
    if min(proxy_gid, wp_gid) <= 0 or proxy_gid == wp_gid:
        raise ValueError("separate non-root service groups required")
    if not 1 <= leaf_days < ca_days <= 3650:
        raise ValueError("invalid certificate validity")
    root = Path(root)
    if not root.is_absolute() or root.parent.resolve() != root.parent:
        raise ValueError("absolute path with non-symlink parent required")
    parent = root.parent.stat()
    if parent.st_uid != 0 or parent.st_mode & 0o022:
        raise ValueError("root-owned, non-writable custody parent required")
    previous = os.umask(0o077)
    created = False
    try:
        root.mkdir(mode=0o700, exist_ok=False)
        created = True
        authority, proxy, client = (root / name for name in ("authority", "proxy", "client"))
        for path in (authority, proxy, client):
            path.mkdir(mode=0o700)
        ca_key, ca_cert = authority / "ca.key", authority / "ca.pem"
        openssl("req", "-x509", "-newkey", "rsa:3072", "-nodes", "-sha256", "-days", ca_days,
                "-subj", "/CN=Bakata Commerce C1 CA", "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-keyout", ca_key, "-out", ca_cert)
        leaf_key, leaf_cert = proxy / "proxy.key", proxy / "proxy.pem"
        csr, ext = authority / "proxy.csr", authority / "proxy.ext"
        openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-sha256", "-subj", f"/CN={HOST}",
                "-keyout", leaf_key, "-out", csr)
        ext.write_text(f"basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:{HOST}\n")
        openssl("x509", "-req", "-in", csr, "-CA", ca_cert, "-CAkey", ca_key, "-CAcreateserial",
                "-days", leaf_days, "-sha256", "-extfile", ext, "-out", leaf_cert)
        openssl("verify", "-CAfile", ca_cert, "-purpose", "sslserver", "-verify_hostname", HOST, leaf_cert)
        password = secrets.token_urlsafe(32)
        digest = openssl("passwd", "-apr1", "-stdin", input_text=password + "\n")
        (proxy / "proxy-users").write_text("wordpress:" + digest + "\n")
        shutil.copyfile(ca_cert, client / "proxy-ca.pem")
        (client / "config.json").write_text(json.dumps({
            "proxy": f"https://{HOST}:8443", "credential": "wordpress:" + password,
            "proxy_ca": "/run/bakata-commerce-client/proxy-ca.pem",
            "provider_ca": "/etc/ssl/certs/ca-certificates.crt",
        }, indent=2) + "\n")
        for directory, gid in [(proxy, proxy_gid), (client, wp_gid)]:
            restrict(directory, gid, 0o750)
            for file in directory.iterdir():
                restrict(file, gid, 0o640)
        # Restricted receipt hashes every staged file without printing key or credential material.
        manifest = {"status": "STAGED_ONLY", "host": HOST, "ca_days": ca_days,
                    "leaf_days": leaf_days, "proxy_gid": proxy_gid, "wp_gid": wp_gid,
                    "files": {str(p.relative_to(root)): {
                        "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                        "mode": oct(p.stat().st_mode & 0o777), "gid": p.stat().st_gid,
                    } for p in sorted(root.rglob("*")) if p.is_file()}}
        (root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        return {"status": "STAGED_ONLY", "host": HOST, "ca_days": ca_days, "leaf_days": leaf_days,
                "certificate_verified": True, "files": len(manifest["files"]), "activation": False}
    except BaseException:
        if created:
            shutil.rmtree(root)
        raise
    finally:
        os.umask(previous)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--proxy-gid", type=int, required=True)
    parser.add_argument("--wp-gid", type=int, required=True)
    parser.add_argument("--ca-days", type=int, default=365)
    parser.add_argument("--leaf-days", type=int, default=90)
    args = parser.parse_args()
    try:
        print(json.dumps(provision(args.root, args.proxy_gid, args.wp_gid, args.ca_days, args.leaf_days)))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # Never print subprocess arguments, stderr or secret contents.
        raise SystemExit("C1 PKI staging failed: " + type(exc).__name__) from None


if __name__ == "__main__":
    main()

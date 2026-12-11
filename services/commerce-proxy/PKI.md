# C1 PKI staging — independent review

This helper prepares a fresh, dedicated commercial proxy CA, server leaf and Basic-auth credential. It does not install containers, edit WordPress, create AWS resources or enable traffic.

Run only in root-owned private custody, after confirming the exact image's proxy GID and WordPress PHP GID. Proposed validity: CA 365 days, server leaf 90 days; operator/A1 to confirm rotation policy. These are not Intelligence certificates. Never copy the authority directory or CA private key into either runtime. Keep the private manifest in restricted custody; only the sanitized final receipt may be shared.

Example for a disposable root-owned test directory (not production):
```sh
install -d -m 0700 /tmp/c1-private-fixture
python3 services/commerce-proxy/provision_pki.py --root /tmp/c1-private-fixture/bundle --proxy-gid 13 --wp-gid 33
```

The generator refuses an existing bundle rather than rotating or overwriting it. It verifies the signed leaf, generates a high-entropy secret via the OS RNG, passes it to OpenSSL through stdin, and separates root-only CA material from the proxy and PHP files. The proxy NCSA hash format is the same APR1 format used in the successful runtime proof. TLS protects Basic authentication. Secret directories/files use 0750/0640; the custody root and manifest are 0700/0600. Mount only the corresponding runtime subdirectory read-only; the client path is a proposed contract and must be reconciled with the actual WP container configuration before installation. Confirm group access inside containers; don't weaken permissions to make mounts work. Do not print or commit any generated material.

Preflight observed in PROD via SSM c531f361-d26a-472e-ae76-d10a27462a8b: x86_64, Docker 29.10.1, Compose 5.8.0, systemd 255, PHP 8.3.37 with curl/HTTPS proxy and readable OS CA, PHP group 33, 1040 MiB available memory, 48 GiB free, existing internal 172.20.0.0/16 network. Both WP and DB have restart=no; host cold boot requires a separately validated recovery procedure. No production secret issuance or container mutation took place.

Local disposable fixture on Linux root/OpenSSL 3.5.5: actual issuance, hostname/chain verification, manifest hash verification, service group permissions, CA separation, APR1 password/hash match, existing-bundle refusal and cleanup passed. No systemd/host reboot, real provider request, or production installation is claimed.

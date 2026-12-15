# Bakatá PROD 4 GB — host assets

Assets installed on the current PROD Lightsail host (`bakata-prod-4gb`,
private `172.26.7.217`, SSM `mi-00a0a0f9c8820db5c`) on 2026-12-15.

| File | Installed as | Purpose |
|---|---|---|
| `bakata-prod-health` | `/usr/local/sbin/bakata-prod-health` | Read-only evidence producer. Writes `/var/lib/bakata/status/current.json` (`bakata-prod-health-v1`) and `/var/lib/bakata/status/host-evidence.json` (existing `bakata-control-host-v1` contract, ≤2048 bytes). |
| `bakata-prod-health.service` / `.timer` | `/etc/systemd/system/` | Runs the health producer every 2 minutes (matches the Control collector freshness window of ≤180 s). |
| `bakata-prod-publish-evidence` | `/usr/local/sbin/bakata-prod-publish-evidence` | Publishes the `bakata-control-host-v1` document to `s3://bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/host/current.json` when the host session can assume `bakata-control-host-evidence`. Fail-soft: without a host session it reports `publish-unavailable` and the local evidence keeps working. |
| `bakata-prod-backup` | `/usr/local/sbin/bakata-prod-backup` | Verified local backup matching the existing candidate contract: `database.sql.gz`, `wordpress.tar.gz`, `SHA256SUMS`, `receipt.json`, plus `restore-drill.json` when a drill is recorded. |
| `bakata-prod-backup.service` / `.timer` | `/etc/systemd/system/` | Daily backup at 08:30 UTC with a randomized delay. |
| `bakata-wp-proxy.service` | `/etc/systemd/system/` | Permanent replacement for the transient `cutover-wp-proxy.service`. Resolves the WordPress container IP at start, so it survives container re-creation and reboot. |

## Install

```sh
sudo install -m 755 -o root -g root bakata-prod-health /usr/local/sbin/bakata-prod-health
sudo install -m 755 -o root -g root bakata-prod-backup /usr/local/sbin/bakata-prod-backup
for u in *.service *.timer; do sudo install -m 644 -o root -g root "$u" /etc/systemd/system/"$u"; done
sudo install -m 644 -o root -g root ../systemd/bakata-prod-ops.tmpfiles.conf /etc/tmpfiles.d/bakata-prod-ops.conf
sudo systemd-tmpfiles --create /etc/tmpfiles.d/bakata-prod-ops.conf
sudo systemctl daemon-reload
sudo systemctl enable --now bakata-prod-health.timer bakata-prod-backup.timer bakata-wp-proxy.service
```

The shared operations lock `/run/lock/bakata-candidate-ops.lock` lives on
tmpfs and must be recreated at boot by the tmpfiles rule; without it the
health and backup units fail closed.

`bakata-wp-proxy.service` must not be started while the transient
`cutover-wp-proxy.service` still owns `127.0.0.1:8080`; it is enabled now and
takes over on the next boot or coordinated proxy restart.

## External dependencies still pending

- Off-host upload from the host needs a scoped S3 writer identity (IAM change,
  not authorized yet). Until then use `push-backup-offhost.ps1` from the
  operator workstation.
- Publication of host evidence uses the session credentials present in
  `/root/.aws/credentials`. They expire; a refresh mechanism or a broker is
  still needed for durable monitoring (owner: A2/Control). The collector marks
  stale evidence as unknown, never as success.
- Control Bakatá publication needs the collector trust rebound from the old
  managed node to `mi-00a0a0f9c8820db5c` (applied in IAM 2026-12-15; collector
  stack deployment is A2).

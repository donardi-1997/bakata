# Bakatá PROD 4 GB — host assets

Assets installed on the current PROD Lightsail host (`bakata-prod-4gb`,
private `172.26.7.217`, SSM `mi-00a0a0f9c8820db5c`) on 2026-12-15.

| File | Installed as | Purpose |
|---|---|---|
| `bakata-prod-health` | `/usr/local/sbin/bakata-prod-health` | Read-only evidence producer. Writes `/var/lib/bakata/status/current.json` (`bakata-prod-health-v1`) and `/var/lib/bakata/status/host-evidence.json` (existing `bakata-control-host-v1` contract, ≤2048 bytes). |
| `bakata-prod-health.service` / `.timer` | `/etc/systemd/system/` | Runs the health producer every 2 minutes and keeps the local evidence documents. Control's S3 publication is owned by A2's `bakata-control-host.timer`. |
| `bakata-prod-backup` | `/usr/local/sbin/bakata-prod-backup` | Verified local backup matching the existing candidate contract: `database.sql.gz`, `wordpress.tar.gz`, `SHA256SUMS`, `receipt.json`, plus `restore-drill.json` when a drill is recorded. |
| `bakata-prod-backup.service` / `.timer` | `/etc/systemd/system/` | Daily backup at 08:30 UTC with a randomized delay. |
| `bakata-wp-proxy.service` | `/etc/systemd/system/` | Permanent replacement for the transient `cutover-wp-proxy.service`. Resolves the WordPress container IP at start, so it survives container re-creation and reboot. |
| `enable-catalog-proxy.sh` | operator-run on the host | Idempotent, backed-up and linted enablement of `BAKATA_COMMERCE_PROXY_CONFIG` in `wp-config.php`, with `--check`, `--apply` and `--rollback [--allow-unpinned]`. `--apply` verifies the login smoke (HTTP 200) plus a tokenless C1 catalog call, and automatically restores the previous backup if the post-replace lint, the graceful reload or either smoke fails; `--rollback` verifies the backup's persisted `.sha256` pin (or an explicit `--allow-unpinned`) and rechecks lint and login after restoring. Temporary candidate/rollback files are removed on every exit. Run only after the client mount exists. |

`enable-catalog-proxy.sh` stages its candidate and rollback copies in the
parent of the `_data` webroot (same filesystem, outside the webroot), keeps
them `0600` until lint passes, then applies the exact `wp-config.php` mode and
aborts if that mode exceeds `0644`. `--apply` and `--rollback` take
`/run/lock/bakata-candidate-ops.lock` non-blocking and abort when it is held;
`--check` is read-only and deliberately takes no lock. When the constant is
already defined, the script only exits 0 after linting the config and running
the same C1 smoke; it never writes in that path.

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
- Publication of host evidence to Control is owned by A2's
  `bakata-control-host.timer` (`/opt/bakata-control/host_observer.py`). This
  package only keeps local evidence; it must not be a second writer of
  `observability/host/current.json`.

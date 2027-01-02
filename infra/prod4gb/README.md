# Bakatá PROD 4 GB — host assets

Assets installed on the current PROD Lightsail host (`bakata-prod-4gb`,
private `172.26.7.217`, SSM `mi-00a0a0f9c8820db5c`) on 2026-12-15.

| File | Installed as | Purpose |
|---|---|---|
| `bakata-prod-health` | `/usr/local/sbin/bakata-prod-health` | Read-only evidence producer. Writes `/var/lib/bakata/status/current.json` (`bakata-prod-health-v1`) and `/var/lib/bakata/status/host-evidence.json` (existing `bakata-control-host-v1` contract, ≤2048 bytes). |
| `bakata-prod-health.service` / `.timer` | `/etc/systemd/system/` | Runs the health producer every 2 minutes and keeps the local evidence documents. Control's S3 publication is owned by A2's `bakata-control-host.timer`. |
| `bakata-prod-backup` | `/usr/local/sbin/bakata-prod-backup` | Verified local backup matching the existing candidate contract: `database.sql.gz`, `wordpress.tar.gz`, `SHA256SUMS`, `receipt.json`, plus `restore-drill-receipt.json` when a drill is recorded in the same run (a drill is a separate manual step; never fabricated). `receipt.json` keeps the legacy prod4gb fields (`producer_schema`, `created`, `host`, `source_commit`, `wp`, `db_client`, `db_tables_in_dump`, `wp_files_in_tar`, `containers`, `offhost`) and also carries the collector contract: `schema` `bakata-remote-backup-v1`, `candidate` `bakata-prod-4gb`, `backup` `backup-<UTCts>`, and per-object `{bytes, sha256, version}` (payload hashes from the actual bytes; `version` is the pre-upload marker `"null"` on-host because the producer runs before any upload). |
| `install-backup-exclusion.sh` | operator-run on the host | Owner step that makes the installed `bakata-prod-backup` leave `wp-content/bakata-private-media` out (`check`, `apply`, `rollback`). See below. |
| `commerce-proxy-add-meta.sh`, `commerce-proxy-add-media.sh` | operator-run on the host | Owner steps that add `graph.facebook.com`, then `lookaside.fbsbx.com`, to the running commerce proxy image (`check`, `apply`, `rollback`). |
| `install-chat-upload-limits.sh` | operator-run on the host; **not yet run** | Raises PHP's upload limits to 17M / 20M under `wp-admin/` only, for the videos of Chats (`--check`, `--apply`, `--rollback`; `--check` fails if the file is there but the limits do not hold). It writes `wp-admin/.htaccess` in the data volume, which releases keep. Rehearsal: `scripts/test-install-chat-upload-limits.sh`. |
| `install-checkout-session-redirect.sh` | operator-run on the host; **not yet run** | Installs `infra/nginx/bakata-prod-sales.conf` (packed next to it) so that `GET /checkout/?session=<token>`, where `/checkout-link/` lands, answers 302 to `/checkout/`; the token never reaches WordPress or a log (`--check`, `--apply`, `--verify`, `--rollback`). It replaces only the pinned previous sales file. Rehearsal: `scripts/test-install-checkout-session.sh` (local nginx 1.24 image). |
| `bakata-prod-backup.service` / `.timer` | `/etc/systemd/system/` | Daily backup at 08:30 UTC with a randomized delay. |
| `bakata-action-scheduler.service` / `.timer` | `/etc/systemd/system/` | Runs the WooCommerce Action Scheduler queue every minute as `www-data` inside the WordPress container (`docker exec`, one runner at a time via `flock`). WP-Cron is not driven by traffic here (the storefront is gated and `next_cron` was `none`), so without this timer scheduled actions pile up past due and WooCommerce shows the "Action Scheduler: past-due actions" notice. |
| `bakata-wp-cron.service` / `.timer` | `/etc/systemd/system/` | Runs due WP-Cron events every minute when `DISABLE_WP_CRON=true`. See `docs/production.md` for the observed host state. |
| `bakata-bcc-media.service` / `.timer` | **Candidate only; do not install yet** | Runs the private attachment CLI independently of WP-Cron. A release without `bakata-core/bin/bcc-media.php` is a no-op. The media CLI, installer rehearsal, backup exclusion and proxy verification are required before rollout. |
| `install-bcc-media-timer.sh` | **Candidate only; not installed by this repository** | Root-only idempotent installer for the two media units, with `--check`, `--apply` and `--rollback`. Pins the exact bytes below, takes the shared operations lock, publishes atomically, and never touches the WP-Cron units. See [Independent media timer](#independent-media-timer-candidate). |
| `bakata-wp-proxy.service` | `/etc/systemd/system/` | Permanent replacement for the transient `cutover-wp-proxy.service`. Resolves the WordPress container IP on its primary network (`bakata-cutover-net-v1`) at start, so it survives container re-creation and reboot. |
| `enable-catalog-proxy.sh` | operator-run on the host | Idempotent, backed-up and linted enablement of `BAKATA_COMMERCE_PROXY_CONFIG` in `wp-config.php`, with `--check`, `--apply` and `--rollback [--allow-unpinned]`. `--apply` verifies the login smoke (HTTP 200) plus the C1 transport+wiring smoke, and automatically restores the previous backup if the post-replace lint, the graceful reload or either smoke fails; `--rollback` verifies the backup's persisted `.sha256` pin (or an explicit `--allow-unpinned` when no pinned candidate exists) and rechecks final lint, graceful and login after restoring. Temporary candidate/rollback files are removed on every exit of the mutating routes. Run only after the client mount exists. |

`enable-catalog-proxy.sh` stages its candidate and rollback copies in the
parent of the `_data` webroot (same filesystem — a device guard rejects a
staging directory on another filesystem — and outside the webroot), keeps
them `0600` until lint passes, then applies the exact `wp-config.php` mode,
verifies it after `chmod`, and aborts if that mode exceeds `0644`. The same
post-`chmod` mode verification runs on the rollback and automatic-restore
paths. `--apply` and `--rollback` take
`/run/lock/bakata-candidate-ops.lock` non-blocking and abort with exit `6`
when it is held; the cleanup trap is installed on those mutating routes.
`--check` is read-only, writes nothing and deliberately takes no lock.
Extra arguments beyond the second are rejected with the usage text and
exit `2`.

When the constant is already defined, the script only exits `0` after
linting the config and running the same C1 smoke; it never writes in that
path. In `--apply` mode the shared flock is taken **before** the smoke
(exit `6`, without writes, when the lock is busy). In `--check` mode there
is no lock, but an already-defined `--check` still **executes the real
external C1 transport probe** (a read-only GET through the proxy with no
integration token); it is not a purely local check.

### C1 smoke (transport + wiring, no guard bypass)

The smoke deliberately avoids the WordPress HTTP helper for the provider:
that helper is reserved to the reviewed connector caller by a priority
guard, and the smoke must not try to satisfy, evade or falsify that guard
(no scripts inside the connector directory, no forged backtraces). It is
split in two pieces, both run as `www-data` from a PHP snippet on stdin:

1. **Piece A — wiring, no network.** Load WordPress and scan administrators
   by ID until one with `manage_woocommerce` is found (the first
   administrator is not assumed capable). Verify the constant is defined
   with the exact expected value, `CatalogProxy` is registered on
   `pre_http_request`, `config.json` is readable and valid JSON with proxy
   exactly `https://bakata-commerce-proxy:8443`, the credential is
   non-empty with the `wordpress:` prefix, and `proxy_ca`/`provider_ca`
   are readable files holding a structurally valid PEM certificate.
   Credential values are never printed.
2. **Piece B — real transport.** A direct libcurl request (no WordPress
   HTTP helper) through the proxy, using the mounted config's proxy,
   credential and both CA files, to
   `https://api.dropi.co/integrations/categories/` with no integration
   token. Redirects are off, peer/host verification is on for both legs
   (`VERIFYHOST=2`) and TLS is never below 1.2 where applicable. An origin
   HTTP response with curl errno `0` (for example `401`) is success; a
   proxy `407`, any transport/TLS error, a timeout or no response is
   failure.

The snippet prints exactly `c1-smoke-ok http=<code>` only on success, and
the shell requires both exit `0` **and** that marker line (`grep`); any
early termination without the marker is a failure. Deadlines: outer
`timeout -k 5 45`, an internal 40s deadline starting before `wp-load`
(`set_time_limit(40)` when available), and HTTP connect/total timeouts
bounded by the remaining time (at most 5s/20s). Killing the `docker exec`
client does not guarantee the PHP process inside the container is killed;
the probe is a read-only GET, so a lingering probe cannot mutate data.

### Rollback details

Explicit `--rollback` restores the newest **pinned** backup. The pin is
verified before staging, and the staged copy's `sha256` is re-verified
against the same pin immediately before the atomic `mv`, closing the
backup→staging TOCTOU window. If the selected pinned backup is not the
most recent backup overall, a warning is printed to stdout before the
`mv`. After the `mv`, the final lint runs before the graceful reload,
then the login smoke. `--allow-unpinned` applies only when **no** pinned
candidate exists at all; with a pinned candidate present the pinned path
is always used. The automatic restore (`restore_previous`) likewise
verifies the pin of the backup it just created and re-verifies the staged
copy before `mv`; pin, `chown`, `chmod`, lint, graceful or login failures
there are hard failures (exit `1`, nothing warn-only) and the backup is
left preserved for manual intervention.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Success (`check-ok`, already-defined smoke passed, applied, or rolled back). |
| `1` | Operational failure, including automatic-restore and explicit-rollback failures and their lint/graceful/login steps. |
| `2` | Usage (including more than two arguments), wrong host, not root, missing wp-config/volume/staging-device mismatch, mode more permissive than `0644`, no backup, backup pin mismatch, or unpinned rollback refused. |
| `3` | Client mount absent in the WP container, or client config/CA files not readable by `www-data`. |
| `4` | Constant state invalid: unexpected value, multiple/commented/repeated mentions, or unrecognized state. |
| `5` | Lint failure, or candidate mode-verification failure. |
| `6` | Shared lock `/run/lock/bakata-candidate-ops.lock` busy or cannot be opened. |
| `7` | Already-defined C1 smoke failed. |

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

## Private WhatsApp media

The files that customers send live in `wp-content/bakata-private-media`. They are
deleted with the chat and after 180 days, so neither backup producer copies them
(`bakata-prod-backup` here and `scripts/bakata_prod_backup.py`, which travels with
the release tools). A restore therefore brings back no media files. Lightsail disk
snapshots still include them.

Releases do not reinstall the daily script or rebuild the proxy image. Before the
release that stores media, the owner runs both steps as root, in this order:
copy each file to the host, verify its sha256, then
`bash -c '. <file>; mediaproxy check'` (`commerce-proxy-add-media.sh`, needs the
Meta step) and `bash -c '. <file>; backupexclude check'`
(`install-backup-exclusion.sh`); run `apply` after a good `check`. Do not invoke
`bakata-prod-backup` by hand during rollout; use its systemd service. A replacement
may be installed while the old backup finishes. If apply or check says `NO LISTO`,
do not release: wait for `bakata-prod-backup.service` to become inactive and repeat
`backupexclude check`. Release only after it reports `YA excluye` with exit 0.
Rolling back the backup step makes the daily backup copy the media again.

Rehearsals: `scripts/test-commerce-proxy-add-media.sh` and
`scripts/test-install-backup-exclusion.sh`.

### Independent media timer (candidate)

`infra/prod4gb/install-bcc-media-timer.sh` is the candidate installer for the
independent media timer. It is not run by a release and nothing in this
repository installs it or makes it active. `--apply` refuses a host other than
the production hostname, a non-root caller, unpinned package bytes, an already
installed unit that differs from the pin, a lint failure, or a stopped
WordPress container. It then installs/enables the timer, runs the service once
and requires `Result=success`, confirms the timer is active, and requires
site HTTP 200 through the local `--resolve` path. Running `--apply` on an applied
install repeats the service and login checks. A failure removes only the units
and boot enablement created by that run; an installed pinned unit is left alone
and a timer that was already active stays active.

The media CLI takes no arguments. It exits `64` with a usage line before loading
WordPress if given arguments (including `--help`) or if PHP does not expose the
argument count. The service treats only `75` (another pass holds
a lock) as a skip; a container lock that cannot be opened or locked exits `1`
with `media-lock-failed`.

The installer accepts only these exact unit bytes (the files in this
directory, unchanged):

| Unit | SHA-256 |
|---|---|
| `bakata-bcc-media.service` | `7782dac5d0d8728f58ef81c474abdbcd0479c7e388611788aaded27bd355417f` |
| `bakata-bcc-media.timer` | `6734e6ef24dc3334ae0238bfe7d76c830f87e34ab6766abd0db650317dfa2bb6` |

Run `--check` before `--apply`. `--check` is read-only and takes no lock;
`--apply` and `--rollback` take `/run/lock/bakata-candidate-ops.lock`
non-blocking and exit `6` when another operation holds it. Unit publication is
a temporary file followed by `mv`. Exit `2` covers usage, host/root and
safety refusals; exit `5` is a `systemd-analyze verify` failure; exit `1` is
an operational failure after the checks.

**Old-release no-op.** On a release whose running container has no
`wp-content/plugins/bakata-core/bin/bcc-media.php`, the service exits `0` without
bootstrapping WordPress, starting WP-Cron, or taking the queue. That is a
successful no-op, not proof that attachments were processed. Attachments are
taken only once the media-aware release is running in the same container.

**Rollback limits.** `--rollback` stops and disables the host launcher and
removes only the media units, after systemd positively reports the timer
disabled/stopped and the service stopped. It does not necessarily kill an
orphaned PHP process already running in the container; the container-side
`flock` is what keeps runs serialized. It does not drain the queue: pending
attachments stay pending. `bakata-wp-cron.service/.timer` and their state are
never named or changed.

Before a future apply, complete the proxy and backup-exclusion owner steps
above; the installer does not prove those prerequisites. Its rehearsal,
`scripts/test-install-bcc-media-timer.sh`, runs in a disposable Ubuntu
container with `systemctl`, `docker` and `curl` shims. It uses no live systemd
or host and verifies, among other cases, first-run cleanup, timer-inactive
failure, rollback, unit hashes, absence of WP-Cron invocation, and unchanged
WP-Cron unit files.

## External dependencies still pending

- Off-host upload from the host needs a scoped S3 writer identity (IAM change,
  not authorized yet). Until then use `push-backup-offhost.ps1` from the
  operator workstation. That script is the upload-time receipt builder
  (following `scripts/candidate_remote_s3.py`): it uploads payloads with a
  stored SHA256 checksum (`--checksum-algorithm SHA256`), captures each S3
  VersionId, and replaces the pre-upload `"null"` versions in `receipt.json`
  with those VersionIds (the `receipt.json` object entry names the local
  predecessor receipt bytes and their VersionId, since a file cannot embed
  its own hash/version). `restore-drill-receipt.json` is included only when a
  drill file is present in the pulled backup; otherwise the entry is omitted
  and collector integrity stays honestly `unknown` until a real disposable
  restore drill produces that object.
- Publication of host evidence to Control is owned by A2's
  `bakata-control-host.timer` (`/opt/bakata-control/host_observer.py`). This
  package only keeps local evidence; it must not be a second writer of
  `observability/host/current.json`.

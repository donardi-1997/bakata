# Recovery

## Failures already seen

| Sign | Cause | What to do |
| --- | --- | --- |
| `bash.EXE` under `system32` in the run; `No such file or directory` for a `.sh` | The runner found WSL's bash. The server was not touched | Start it only through `deploy.py launch` |
| Admin answers 502, `/` still 200 | `bakata-wp-proxy.service` points at a wrong address (`/run/bakata-wp-ip`) | Compare it with the WordPress address on `bakata-cutover-net-v1`; restart the proxy |
| `ModuleNotFoundError` while preparing (2026-12-25) | The bundle lacked a module that the rehearsal had by other means | The rehearsal has only the bundle now. Nothing changed on the host: give a new line |
| `migration-policy-unverified` | `/etc/bakata/migration-policy.json` pins another digest | Prepare again, or restore the policy (below) |
| `no-backup` or `backup-too-old` | The backup of the preparation is older than 24 h. The daily timer writes elsewhere and does not count | Run the owner's line again |
| `ATENCION: fallo el respaldo` | The backup stopped WordPress and it did not come back. `/` hides it | The owner runs `sudo docker start bakata-cutover-wp`; confirm `/wp-login.php` is 200, then find why the backup failed |
| `LEFT ON` after a launch | The run may still be deploying | Open it in GitHub. Turn the runner off (`taskkill /PID <PID> /T /F`) only when it is finished |
| `DETENIDO: ... release esperado` | Production runs something else | `check` again; package with the right `--previous` |
| `rolled-back` | The executor restored the previous release | Read the receipt; do not launch until the cause is known |

`/` is a static page: it stays 200 while WordPress is down. Judge WordPress by `/wp-login.php`.

## Revert

The executor and its rollback are tested in CI. This manual revert has **not been
exercised in production**: say so before using it.

1. The running release must be `<new>` and `<old>` must have a verified deploy record (kept 90 days).
2. The owner restores the policy of the old release, and takes a backup if the last one is older than 24 h:

   ```powershell
   ssh -t -i "$HOME\.ssh\LightsailDefaultKey-us-east-1.pem" ubuntu@98.86.5.107 'sudo python3 /root/bakata-<new8>/tools/bakata_prod_backup.py && sudo install -m 400 -o root -g root /root/bakata-rollback-<new8>/migration-policy.json /etc/bakata/migration-policy.json && echo POLITICA-ANTERIOR-LISTA || echo NO-COMPLETADO'
   ```

3. `python $D launch <new> --operation revert --base <old>`

Data written by the new release stays. It is only safe if its policy was true.

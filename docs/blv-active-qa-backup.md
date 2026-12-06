# BLV — active QA maintenance gate, 2026-12-05

## Evidence obtained without stopping application
- #173 merged at 88ab5db; exact head Foundation PASS. QA source remains 6f4768d, nine local entries. SSM dbb5bf37-572c-4ba3-94e6-95bc4ef8e608: WP/DB running; DB healthy, sandbox approval=1; cron timer active, service activating; Basic Auth 401. WP mounts core/theme/MU readonly, no independent dashboard mount. Existing lifecycle lock root-owned 0644; store.env root-only 0600.
- Ninth local file is regular, root-private, 4306 bytes, outside first-party/QA infra/docs. SSM bb5ececf-1ee7-41a7-a0ab-45649890b221 SUCCESS: copied and read-back verified under shared lifecycle lock in a root-only local backup; path and contents intentionally omitted. No candidate change. Eight previous overlay copies remain separate. This is not an operational backup.
- SSM a161291b-667a-4d34-b96a-14a7f91ad268: both named volumes local and exact mountpoints, DB private network only and no published ports; event scheduler OFF, zero non-InnoDB base tables. Cron units loaded. 49 GiB disk free at prior probe.
- Production read-only SSM f32c1eb8-3b3a-49f4-86bb-dc881a8896e3 SUCCESS: public HTTPS 200, WP/DB running, DB healthy, repository clean at 55c594b04dd49c9a6f3fbc82726e89760517bc65 (main 88ab5db is 84 commits ahead, no divergence). 9 local completed backup directories, newest 2026-12-05 08:01:38 UTC; timer active. Directory presence is not checksum/restore/S3 verification. Production untouched except read-only diagnostics.

## Capture plan
scripts/bpr_qa_backup_gate.py is QA-only, no automatic quiescing, no deployment. Default invocation inspects and returns blocked unless WordPress is stopped, cron timer and service inactive, DB healthy and isolated with no other active clients/writable volume aliases, no events or nontransactional tables. It acquires existing QA lifecycle lock without truncating it. Only an explicitly approved maintenance window may stop writers; wait for existing jobs to complete rather than interrupting a provider operation. Recheck active checkout/payment status, maintain Basic Auth and record exact container identities, stop timer, drain service, then stop WP without deleting it or volumes. External operator must prevent concurrent maintenance, timer reactivation or manual DB writes for the whole window; the lock and sampled checks cannot prove absence of every host writer.

With approved window and externally quiesced writers:
```sh
sudo python3 /path/to/reviewed/scripts/bpr_qa_backup_gate.py
sudo python3 /path/to/reviewed/scripts/bpr_qa_backup_gate.py --capture --authorization 'CAPTURE QUIESCED BAKATA QA BACKUP'
```
Capture private local DB dump, whole named WP volume, candidate worktree including local files (except .git), and store.env, under root-only /var/backups/bakata-qa. Verify gzip/tar and checksums; require matching quiescence/identity observations before and after. It never restarts or stops a service, restores DB, uploads backup, deletes old backups or authorizes release. Keep existing candidate and metadata; verify restore in an isolated destination and secure off-host copy before relying on this backup. A capture result does not prove exact consistency against an uncoordinated external writer, nor restoration of host infrastructure or secrets beyond store.env. No active backup captured in this PR. Tests are offline gate checks; real capture path requires isolated rehearsal and window approval. Do not run historical deploy wrapper (approval=1). Resume prior service configuration only under operator control; no unapproved new payments.

For the candidate archive specifically, the gate now builds a deterministic
tree inventory immediately before and after `tar`, and once more after the
quiescence snapshot. It opens directories/files relative to directory file
descriptors with `O_NOFOLLOW`, compares Linux mount IDs from
`/proc/self/fdinfo` as well as device IDs to reject nested and same-filesystem
bind mounts, does not traverse symlinks, rejects special files, and excludes
only the root `.git` entry to match the tar exclusion. If mount-ID evidence is
unavailable, the inventory fails closed.
Each inventory entry records a base64-encoded relative path, type, mode and
size; regular files and symlink targets have SHA-256 hashes. A canonical
content-tree digest is paired with an observation digest over device/inode and
mtime/ctime metadata, so a write-and-restore between samples is also detected
when the filesystem reports its ctime change. The local backup contains
`candidate-tree-inventory.json`, while its receipt records the
before/archive/after content and observation digests plus counts. This catches
content drift even when Git status is unchanged (for example, a changed ignored
file), but cannot prove that a writer did not change and restore bytes between
observations while concealing all metadata changes. The explicit operator
barrier against concurrent host writers remains mandatory.

#172 handles QA payment policy; #175 handles production promotion gates. This PR does not modify either branch's paths. Before actual transition choose merged exact SHA with green CI, approved runtime and a reviewed active adapter, and document rollback without restoring stale financial data. Production remains NO-GO.

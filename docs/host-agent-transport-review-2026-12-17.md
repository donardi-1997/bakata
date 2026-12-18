# Host Agent pull transport — consolidated review evidence (A0 order a3e4b821)

Date: 2026-12-17 · Branch `task/a0-host-agent-transport` from `main` `efe974ef`
· Worktree `C:\Users\25fel\Documents\Bakata-A0-HostAgent`
Status: **offline review only**. No AWS, PROD, remote TEST, activation, merge or
Full CI. No SSM was disabled. No owner authorization was granted or consumed.

## Scope reviewed

| Surface | Evidence |
| --- | --- |
| Pull transport client | `infra/host-agent/host_agent_sdk.py:8-16`: `connect_timeout=5`, `read_timeout=10`, `total_max_attempts=1`, no FIPS/dualstack, configured endpoints ignored, `proxies={}`, proxy CA bundle disabled, CA bundle pinned to the provisioned SDK file. |
| Signal-only poller and re-arm | `host_agent_poll_signal.py`; `systemd/bakata-host-agent-poller@.service:45-60`: `Restart=on-failure`, `RestartSec=30s`, `StartLimitIntervalSec=300`, `StartLimitBurst=3`; only identifiers/hashes in `signal.json`, consumed mark written by the executor. |
| Executor session | `systemd/bakata-host-agent-executor@.service:47-58`: on-demand `oneshot`, `TimeoutStartSec=700s` below the 900 s session TTL, `--no-stage`, private state, signal read-only. |
| Connectivity loss and recovery | `scripts/test_bci_host_agent_pollsignal.py:390-405` (slot unavailable => local `blocked`, signaled identity preserved), `:441-443` (three blocked cycles keep `slot-unavailable`), `:569-570` (`credentials-unavailable` blocked). Restart loses cache, not consumption: entry mark/high-water/claim/consumed confirmation. |
| Minimal IAM | `infra/iam/bakata-host-agent-identity.proposed.json` and `...-minimal.proposed.json`: exact-prefix `GetObject`/`GetObjectVersion`, create-only `PutObject` with `If-None-Match: *` and `AES256`, `s3:ResourceAccount` condition, no `List`, `Delete`, wildcard action or `ssm:*`; poller session reads only the exact slot, executor session narrowed per `operation_id`. |
| Commerce/Intelligence isolation | Separate poller/executor UIDs and private state roots; only `signal.json` (poller writes, executor reads) and `consumed-signal.json` (executor writes, poller reads) are shared; no cross-writes; no SSM client on the poller path. |
| Bucket guards | `infra/iam/bakata-host-agent-bucket-guards.approved.json`: Deny unencrypted/non-conditional writes, deletion and slot overwrite. |

## Test evidence (offline, WSL Ubuntu, Python 3.12)

```
python3 -m unittest discover -s scripts -p "test_bci_host_agent*.py"
Ran 381 tests in 16.520s
OK (skipped=7)
```

The 7 skips are platform-only (POSIX `fcntl`/`O_NOFOLLOW`/symlink privilege on
Windows); the surrounding logic uses injected lock/durability doubles.

`python scripts/bci.py fast`: 66 pass, 5 skip, 0 fail on the merged `main`
tree at `0544ac06` (recorded in the previous A3 run; host-agent tests included
in the 381).

## Findings

- **No local transport blocker requiring a code correction was identified**
  in this pass: timeouts are bounded, retries are not blind, endpoints and
  proxies are pinned, unavailability is `blocked` without S3 writes, and the
  session separation prevents the poller from executing.
- **Open owner/authorization items (not local blockers):**
  Roles Anywhere trust anchor/profile/certificate for the Host Agent,
  bucket-policy guards, installation of the split units, and live
  accreditation (runbook gates). None is applied here.
- The live SSM-disabled proof and the real signer remain accreditation
  gates, not something this offline order can execute.

## Addendum 2026-12-18: conformity with the Ed25519 verifier `ad70fb1a`

Order A0 `a3f9c921`: compare this transport evidence (`bfe70aad`) with A1's
verifier commit `ad70fb1a` and correct own incompatibilities offline.

- `git merge-base bfe70aad ad70fb1a` = `efe974ef` (same base).
- `git diff --name-only bfe70aad ad70fb1a` = only three paths: this document
  (present only on the A3 side), `infra/host-agent/host_agent_ed25519.py`
  (new, 418 lines) and `scripts/test_bci_host_agent_ed25519.py` (new, 351
  lines). Every transport module is byte-identical between both commits.
- Combined offline suite at `ad70fb1a` (WSL Ubuntu, Python 3.12):
  `Ran 418 tests in 18.911s` / `OK (skipped=7)` (381 previous + 37 new
  Ed25519 assertions; the 7 skips are the same platform-only ones).
- Interface check: no transport module imports `verify_act`/`verify_anchor`
  or `host_agent_ed25519` yet (`git grep` at `ad70fb1a` finds the names only in
  the new module itself). There is therefore no code-level incompatibility to
  correct on the transport side; integration of the verifier into the runtime
  is a separate future step.
- Own corrections made: none to the transport; this addendum is the only
  change. The Ed25519 verifier's own semantics (registry, rotation,
  watermark, anchor chain) remain A1's lane and are not re-certified here.

## Boundaries respected

No AWS CLI, no PROD/TEST access, no pull activation, no SSM change, no unit
installed, no merge and no Full CI. Only local files in a separate worktree
and the offline test suite were used.

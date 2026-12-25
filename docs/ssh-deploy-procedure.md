# SSH deploy procedure (Bakata)

Status 2026-12-21. How the owner asks for a deploy or a revert and what the
agent does. The workflow is `.github/workflows/deploy-release-ssh.yml`
(PR #817, manual dispatch).

The steps for production, with their scripts and known failures, are in the skill
`.opencode/skills/bakata-prod-deploy` (first used by hand on 2026-12-24 and 2026-12-25).
The local runner is off by default and only on during a launch.

## What the owner can ask

- «despliega el último commit validado a producción»
- «despliega <sha> a qa»
- «revierte producción a <sha>» (the SHA must have a previous verified record)

## What the agent does

1. Resolve the target: the given SHA, or the newest commit on `main` whose
   `ci.yml` run is green. Never a branch head without CI.
2. Confirm the SHA is a 40-hex commit, an ancestor of `main`, and has a green
   `ci.yml` run for that exact SHA.
3. Confirm the release is staged on the target host
   (`/srv/bakata/releases/<sha>-<digest>`). If it is not, prepare it
   with the owner: staging is a root action the workflow cannot do.
4. Dispatch the workflow with the exact inputs
   (`environment`, `sha`, `release_digest`, `confirm=<environment>`; for a
   revert `base_sha` instead of a new digest) and read the run URL back.
5. Watch the run. Read the `deploy-record` artifact: schema, `sha`,
   `correlation_id`, `state`, `verified`, and the release basename
   `<sha>-<digest>`. A blocked row is a result, not a failure to retry.
6. Verify the final state: the host receipt, the ledger tail, the `current`
   pointer and the health check (with host access), or report exactly what
   remains manual.
7. On failure: report the exact reason and stop. Never retry blindly, never
   reuse an approval, never send the same order through a second channel.

## Preconditions per environment (owner)

- A GitHub Environment (`qa`, `production`) with a required reviewer.
- Secrets: `DEPLOY_HOST`, `DEPLOY_USER`, `DEPLOY_SSH_KEY_B64`,
  `DEPLOY_KNOWN_HOSTS` (pinned, never trust-on-first-use).
- On the host: a deploy user, a sudoers rule restricted to the fixed
  `/usr/local/sbin/bakata-prod-release`, and a readable release store.
- The release already staged for the exact SHA and digest.
- A recent backup for the executor and the runtime activation contract.


## Recovered environment data (documented, not revalidated here)

| Item | Value | Source |
|---|---|---|
| Production host (Lightspeed/Lightsail, historical name) | `bakata-dev-2gb`, us-east-1, IP `98.86.5.107`, SSM node `mi-03c850e1e5e8f0cc5` | `docs/bpr-production-readiness.md:24`, `docs/prod-candidate-cutover-plan-2026-12-08.md:9`, `docs/aws-operational-readiness.md:43` |
| QA host | `bakata-qa-2gb`, IP `34.197.184.42` | `docs/bpr-production-readiness.md:24` |
| Sandbox host | `bakata-sbx-c8-sandbox`, `ubuntu@3.89.147.155` | `docs/c8-ga11-acta.md:5` |
| Production classification | `bakata-dev-2gb` is production by the owner-approved association with the public domains (its name is historical) | `docs/infrastructure.md:3` |

These are documented values, not live reads: ports, keys, installed wrappers, release store and backup timer on production are UNVERIFIED.

## Wrapper contract (from the repo)

`infra/ops-control/bakata-prod-release.sh` (installed as `/usr/local/sbin/bakata-prod-release`):
- exactly two arguments; `sha` must be 40 lowercase hex, `cid` 64 lowercase hex, or it exits non-zero without running anything;
- runs `/usr/local/lib/bakata/release_executor.py --sha --correlation-id` (the reviewed entrypoint with the runtime adapter), never an arbitrary command;
- publishes evidence afterwards without changing the transaction's exit status; stdout is the receipt JSON.

The installed copy on each host must be compared byte for byte with this file before it is trusted (unverified on the sandbox and on production).

## Sandbox checks to run once (root)

```bash
ls -l /usr/local/sbin/bakata-prod-release
sudo -l -U ubuntu | grep bakata-prod-release
sudo ls /srv/bakata/releases/ | tail -5
sudo cat /srv/bakata/releases/<sha>-<digest>/runtime-manifest.json | head -5
```
## Hard rules

- One deploy channel at a time. Never `idle` over the frozen sandbox lineage.
- No expired approval is reused; no approval is simulated.
- The agent never merges to `main`, changes IAM or production without express
  owner approval.
- A12-4 and A12-6 remain deferred: this SSH path does not accredit them.

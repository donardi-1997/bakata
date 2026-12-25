---
name: bakata-prod-deploy
description: "Trigger: desplegar a producción, deploy to production, publicar release, revertir producción, volver atrás, rollback. Deploy or revert a Bakatá release on bakata.store from the owner's PC."
---

# Bakatá production deploy

## Activation Contract

Use for a deploy or revert of `bakata.store`. Not for QA, for opening the store,
or for publishing products: those are separate owner decisions.

## Hard Rules

- Deploy only with the owner's approval in this conversation, for a commit on `main` with green Full CI.
- Say what else goes in: a release carries everything merged since the running one, including other agents' work.
- Never read SSH keys or `wp-config.php`, and never log in to the server. The owner runs server steps and pastes the output.
- One launch at a time. Never stop a launch while its run is in progress.
- A failure is diagnosed before any retry. Never edit the server to force a deploy through.

## Decision Gates

| Situation | Action |
| --- | --- |
| No stored data or schema changes since the running release | `--policy no-data-change` |
| Changes only add; old code works with the new data, checked by running old → new → old | `--policy backward-compatible` |
| Old code would break on the new data | Stop; ask the owner |
| Anything answers 502, or `STOP:` / `DETENIDO` / `NO-COMPLETADO` appears | `references/recovery.md` |
| A runner is already on | Find who started it; never kill it blindly |

## Execution Steps

`D=.opencode/skills/bakata-prod-deploy/assets/deploy.py`, from the repository root, with Python, `gh` and Docker.

1. `python $D check <sha>`. Review the listed changes and choose the policy from the diff.
2. Get the owner's approval, naming the commit and everything it carries.
3. `python $D package <sha> --policy <policy> --evidence "<why>"`. Give the owner the printed line unchanged.
   Tell her that the admin stops for some seconds and nothing is activated yet.
4. Wait for `LISTO PARA DESPLEGAR`. Its `SHA` must be the approved one; copy its `DIGEST`.
5. In the background: `python $D launch <sha> --digest <digest>`. It must run within 24 hours of step 4.
6. Look at what changed in the admin (read-only), when a signed-in session is available.

## Output Contract

Report the commit, run link, what was verified, what could not be seen, whether
the runner is off, and what remains for the owner. Never call it deployed without `verified True`.

## References

- `references/recovery.md`: failures seen, and how to revert.
- `docs/production.md`: verified facts of the host. Other changes on it: the `bakata-server-step` skill.
- `docs/ssh-deploy-procedure.md`: workflow and host contract.

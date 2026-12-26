---
name: bakata-server-step
description: "Trigger: change something on the production server, nginx, systemd, wp-config, script for the owner, comando para el servidor, SSH step. Prepare one safe step that the owner runs on the Bakatá host."
---

# A step on the production host

## Activation Contract

Use when something must change or be read on `bakata-prod-4gb` outside a release. Releases use the `bakata-prod-deploy` skill.

## Hard Rules

- The owner runs it. Never log in, read SSH keys or ask for secrets.
- The repository is not the server. Read the real file first, and build and rehearse on that copy.
- Every step checks before changing, restores by itself if a check fails, and can be repeated.
- Closing something never opens it again, whatever the checks say.
- One line per message, tested as a whole. No double quotes inside the remote command.
- Reading service configuration is fine; `wp-config.php`, environment files and keys never leave the server.

## Decision Gates

| Situation | Action |
| --- | --- |
| You assume a path, address or version | Ask for a read-only line first |
| The file differs from the repository | Record the real one in the repository, then work on it |
| The rehearsal has one file where the server has two | It is not a rehearsal; copy the layout |
| It touches access, data or delivery | Native or independent review before giving the line |
| It failed on the server | Explain the cause and confirm the current state before another attempt |

## Execution Steps

1. Read `docs/production.md`. Request what is missing with one read-only line that saves to `Documents\bakata-deploy`.
2. Write the script on the model of `infra/nginx/showcase.sh`: check, change, verify, restore.
3. Rehearse in a container with the same Ubuntu and program versions: success, repeat, each failed check, an interruption and two at once.
4. Pack it, and pin its sha256 in the line for the owner.
5. After she pastes the output, verify from outside with public requests.
6. Update `docs/production.md` with what is now true, and its date.

## Output Contract

Give the line, what it changes, what success looks like, what happens if it fails, and how to undo it.

## References

- `references/owner-line.md`: the line to give her, and what the script must guarantee.
- `docs/production.md`: verified facts and past traps.

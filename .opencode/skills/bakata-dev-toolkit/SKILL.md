---
name: bakata-dev-toolkit
description: "Trigger: tool not found, PATH, CRLF, cache, slow machine, heavy tests, slots, inventory, dev doctor. Diagnose the Bakatá local environment and share the machine between agents."
---

# Bakatá Developer Toolkit

## Activation Contract

Use before a long local session, when a tool "is installed but not found", or before a memory-heavy suite. Not for the content of a failing test.

## Hard Rules

- Never stop containers or sessions of another agent. Never restart Docker or WSL.
- Never change global `core.autocrlf`: `.gitattributes` already pins LF.
- Never delete a slot lease owned by a live process.
- Cleanup is a dry run until the owner approves the list.

## Decision Gates

| Situation | Command |
| --- | --- |
| Tool missing or wrong version | `python scripts/dev_doctor.py` |
| Fix PATH, with a backup | `python scripts/dev_doctor.py --fix-path` |
| Files show as modified by line endings | `python scripts/dev_doctor.py --fix-eol` |
| Heavy suite | `python scripts/dev_slot.py run --timeout 900 -- <command>` |
| Little disk, or many worktrees | `python scripts/dev_inventory.py` (read-only) |
| Shared caches | `python scripts/dev_cache.py --stats` |

## Execution Steps

1. Load the environment: `. .\scripts\dev_env.ps1` in PowerShell, or `source scripts/dev_env.sh`.
2. Run the doctor. Exit `0` is healthy, `1` a required failure, `2` a warning under `--strict`.
3. Fix only what it marks as required.
4. Run heavy suites inside a slot. Slots are shared by every worktree of the machine.

## Output Contract

Report what failed, what you changed, and what still needs the owner.

## References

- `docs/developer-toolkit.md`: every command, variables and limits.

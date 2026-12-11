---
name: bakata-dev-toolkit
description: Diagnose the Bakatá local environment, refresh PATH and shared caches, and coordinate heavy test suites with cross-worktree slots.
---

# Bakatá Developer Toolkit

Use this skill before a long local session or when a tool "is installed but not
found".

## Diagnose

```powershell
. .\scripts\dev_env.ps1                 # Windows: refresh PATH + caches
python scripts\dev_doctor.py            # human table
python scripts\dev_doctor.py --json     # machine-readable evidence
python scripts\dev_doctor.py --fix-path # append only existing dirs, with backup
python scripts\dev_doctor.py --fix-eol  # normalize CRLF working-tree copies
```

Exit codes: `0` healthy, `1` required failure, `2` warning under `--strict`.
Never change global `core.autocrlf`; `.gitattributes` already pins LF.

## Shared caches

```powershell
python scripts\dev_cache.py --stats
python scripts\dev_cache.py --shell powershell
```

## Heavy-suite slots

Run RAM-heavy suites inside a slot so parallel agents do not exhaust memory:

```powershell
python scripts\dev_slot.py status
python scripts\dev_slot.py run --timeout 900 -- python scripts\bci.py fast
python scripts\dev_inventory.py            # read-only; cleanup is dry-run
```

Slots are machine-wide (`%LOCALAPPDATA%\Bakata\slots` on Windows). Leases are
released on signals, reclaimed when the owner PID is gone, and expire after
`BAKATA_SLOT_TTL`. Override the count with `BAKATA_TEST_SLOTS`; never delete a
lease owned by a live process.

## Guardrails

- Do not stop containers or sessions owned by another agent.
- Do not restart Docker or WSL.
- Full CI (`python scripts/bci.py full`) remains required before merge/deploy.
- See `docs/developer-toolkit.md` for the full command reference.

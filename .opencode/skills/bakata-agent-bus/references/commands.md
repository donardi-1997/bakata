# Agent Bus commands

Run `python scripts/bab.py <command> --help` for its options; `workspace` has one more level: `workspace claim --help`.

## Messages

```powershell
python scripts\bab.py init
python scripts\bab.py status --agent A1 --goal "..." --task "..." --worktree "C:/path" --responsibility "..."
python scripts\bab.py send --from A1 --to A2 --type request --subject "Review" --content "Please review PR #123" --priority high
python scripts\bab.py inbox --agent A2
python scripts\bab.py inbox --agent A2 --triage
python scripts\bab.py ack --agent A2 --informational
python scripts\bab.py wait --agent A2 --timeout 60 --actionable
python scripts\bab.py ack --agent A2 <message-id>
python scripts\bab.py broadcast --from A1 --subject "All hands" --content "..."
python scripts\bab.py board
```

`--json` is available on `inbox`, `wait`, `status` and `board`.

## Supervisor (dry-run first)

```powershell
python scripts\dev_supervisor.py register --agent A4 --session-id $env:OPENCODE_SESSION_ID --worktree "$PWD" --consent
python scripts\dev_supervisor.py status
python scripts\dev_supervisor.py plan
python scripts\dev_supervisor.py run            # dry-run
python scripts\dev_supervisor.py stop           # global manual stop
```

- Register only your own session, with explicit `--consent`.
- `--apply` spends tokens: use it only with operator authorization.
- The supervisor sends one fixed instruction to check BAB and continue the goal; it never injects message content as instructions.
- Never resume sessions stopped by the operator, quota or external authorization; `STOP` wins.

## Workspace

```powershell
python scripts\bab.py workspace task add --title "..." --owner A4 --priority high --depends-on task-...
python scripts\bab.py workspace task list --json
python scripts\bab.py workspace claim file:scripts/bab.py --agent A4 --task task-... --ttl 3600
python scripts\bab.py workspace release file:scripts/bab.py --agent A4
python scripts\bab.py workspace claims --all --json
python scripts\bab.py workspace checkpoint --agent A4 --note "..." --task task-...
python scripts\bab.py workspace board --json
```

- Claims expire and can be recovered. Task dependencies are checked for cycles; `ready` means every dependency is done.
- `board` is the central view for Control metrics; an unknown session state stays `unknown`.
- The bus lives outside Git worktrees: `git status` must never show its files.

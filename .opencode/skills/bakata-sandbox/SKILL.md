---
name: bakata-sandbox
description: Start, inspect, provision and reset isolated Control, Intelligence or local PROD-rehearsal WordPress sandboxes with independent ports, volumes, databases and browser profiles.
---

# Bakatá Sandbox

Each sandbox is a separate Compose project scoped to this worktree:
`bakata-sbx-<worktree-hash>-<environment>`. Ports, network, volumes, database,
credentials and browser profile are independent.

## Lifecycle

```powershell
python scripts\dev_sandbox.py list
python scripts\dev_sandbox.py init control
python scripts\dev_sandbox.py up control --mail
python scripts\dev_sandbox.py bootstrap control
python scripts\dev_sandbox.py status control
python scripts\dev_sandbox.py env control --shell powershell | Invoke-Expression
python scripts\dev_sandbox.py logs control --tail 50
python scripts\bci.py e2e list
python scripts\bci.py e2e run catalog --sandbox control
python scripts\dev_sandbox.py down control --volumes   # only this project
```

Environments: `control`, `intelligence`, `prod` (local rehearsal, never real
production). `up` waits for healthchecks; `bootstrap` installs WordPress,
WooCommerce, Bakatá Core and the theme with pinned versions.

## Inspect isolation

```powershell
docker compose ls --format json
docker ps --filter "label=com.docker.compose.project=bakata-sbx-a40d48-control"
```

## Guardrails

- Never touch a Compose project you did not create; never run global `docker prune`.
- Never restart Docker or WSL, and never reuse sandbox credentials outside localhost.
- `prod` is a local imitation: no commercial data, no supplier orders, no real payments.
- Resource caps live in `compose.sandbox.yaml`; keep images pinned by digest/version.
- See `docs/developer-toolkit.md` for ports, Mailpit and reset semantics.

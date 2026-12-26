---
name: bakata-sandbox
description: "Trigger: local store, sandbox, preview, try in WordPress, E2E, browser test, disposable database. Start, fill, test and remove an isolated Bakatá WordPress on this machine."
---

# Bakatá Sandbox

## Activation Contract

Use to try a change in a real WordPress and WooCommerce, or to run an E2E suite. Each sandbox is its own Compose project, `bakata-sbx-<worktree-hash>-<environment>`, with its own ports, database and browser profile.

## Hard Rules

- Touch only projects you created. Never run a global `docker prune`.
- `prod` is a local imitation: no customer data, supplier orders or real payments.
- Never use sandbox credentials outside localhost.
- Sample products stay local; never copy them to production.
- Keep images pinned by digest or version.

## Decision Gates

| Need | Environment |
| --- | --- |
| Store, theme, Core, WhatsApp | `control` |
| Market research services | `intelligence` |
| Rehearse a production change | `prod`; for the host itself use the `bakata-server-step` skill |

## Execution Steps

1. `python scripts/dev_sandbox.py init control`
2. `python scripts/dev_sandbox.py up control --mail`, which waits until it is healthy.
3. `python scripts/dev_sandbox.py bootstrap control` installs pinned WordPress, WooCommerce, Core and theme.
4. `python scripts/dev_e2e.py list`, then `run <scenario> --sandbox control`. `catalog` repeats the CI job `browser_catalog`.
5. `python scripts/dev_sandbox.py down control --volumes` removes only this project.

## Output Contract

Report the project name, URL, what you ran with its result, and whether it is still up.

## References

- `docs/developer-toolkit.md`: ports, Mailpit, reset and limits.

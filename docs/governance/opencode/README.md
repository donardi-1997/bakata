# BAO-04 — OpenCode agent profiles (opt-in)

## Status
Thirteen reusable profiles for OpenCode V2. This is a candidate configuration, not an active OpenCode configuration. It is intentionally outside automatic discovery paths. Do not copy it into an existing configuration until version and plugin compatibility are verified. BAO-01 governance PR #139 has merged; review its controls before adoption.

Static candidate validation (no agent activation or model calls):

```sh
python scripts/test_bao_agents_v2.py
```

This checks the documented V2 agent/rule schema subset, all 13 names, ordered-rule outcomes for synthetic secret/path canaries, default deny, director-only registered subagents, scoped edit approvals, and no shell/MCP/external-directory grants. It is not a substitute for checking effective runtime permissions.

## Activation checklist (operator)
1. In the actual installation run `opencode --version`, `opencode --help` and inspect installed OMO version and its documented configuration locations. Do not expose auth files, tokens, environment values or provider credentials. If V1 or an unsupported edition, stop; adapt the profile using the corresponding documented permission schema and independently review it. Do not let unknown fields silently weaken permissions.
2. Use a disposable clean checkout/worktree on a dedicated branch, with only tracked sanitized code and fixtures. No customer records, environment secrets, provider credentials, production connections, host mounts, personal files, or inherited write-capable MCP servers. Use an isolated account/container where feasible. Do not install new packages or initiate model requests without authorization; inference may incur cost.
3. Inspect all effective project/global configuration, plugin overrides and saved permissions before enabling. Back up local config privately. Merge only the named agents from `agents.v2.json` into an isolated V2 configuration; never overwrite existing settings. No default-agent switch, model pinning, plugin changes, connector additions, scheduling or automatic production action.
4. Confirm the 13 names are available using commands/UI supported by the installed version. Select bakata-director explicitly. If effective permissions cannot be verified, stop. The named profiles do not restrict built-in agents, plugins, other sessions or OS-level tools.
5. With an approved inference budget, ask the director for a read-only review of AGENTS.md using bakata-cto and bakata-qa; verify child reports and independent review. Confirm unlisted agents cannot be launched and child agents cannot recursively delegate. Confirm read outside checkout, secret fixture reads, edit by QA, shell and MCP actions are denied; use synthetic canaries and harmless requests, never real credentials. For backend/frontend, confirm scoped edits ask, rejection leaves files unchanged, out-of-scope edits deny. Test in isolation with a harmless synthetic file only.
6. Operator runs appropriate tests in a separate isolated runtime after reviewing changed code. No shell, Git commit/push, cloud or payment tools are granted to these profiles. A developer must have explicit file scope and an isolated branch before editing. Do not run backend and frontend concurrently on shared QA paths. Record version, plugin version, test evidence, actual effective permissions and acceptance. Stop on failure. Approval remains human.

## Example delegation
Select bakata-director and ask: "BAO smoke: review AGENTS.md and propose two checks for checkout using bakata-cto and bakata-qa. No edits, shell, web or external tools. Report actual evidence and unresolved items."

## Task contract
Input: task ID, assigned role, objective, allowed files, dependencies, acceptance criteria, approved scope/budget and evidence links or sanitized extracts. Output: task ID, findings or changes, actual tests versus proposed commands, evidence, blockers, next action and external effects. An independent reviewer accepts; the operator records the result in the private task board. No private URLs or financial data in public Git.

## Limitations
The ordered V2 permissions deny by default and allow selected project reads, named child agents (director only), and approval-gated edit paths (backend/frontend only). They are not a host sandbox; allowed paths can contain sensitive untracked files, so a clean isolated checkout is required. Plugins/global configuration can affect effective behavior. No web, Drive, AWS, external tools or shell is enabled by these profiles. Commercial roles analyze supplied evidence only. Step limits are not cost ceilings; the parent prompt limits delegation but is not a hard concurrency quota. Version/OMO compatibility and live delegation are unverified until the operator runs the checklist.

References: https://opencode.ai/docs/agents/ ; https://opencode.ai/docs/permissions/ ; https://opencode.ai/docs/migrate-v1 ; https://omo.dev/docs

## BAO-07 / BAO-08 — historical runtime evidence, not activation

The original V1/OMO adapter and model-specific routes are archived. The project currently avoids Luna; no alternative provider/model has been selected in this candidate. Root auto-discovery configuration, launcher and model-specific generator are intentionally absent. See [recovery manifest](recovery-2026-12-05.md), [BAO-07 evidence](bao-07-opencode-omo.md) and [BAO-08 evidence](bao-08-acceptance.md). Historical instructions referring to the old launcher or root configs are not current runbooks. Do not activate or invoke inference from this candidate. Runtime permission, delegation, concurrency and human acceptance remain NO-GO.

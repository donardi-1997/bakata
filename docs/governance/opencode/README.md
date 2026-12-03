# BAO-04 — OpenCode agent profiles (opt-in)

## Status
Thirteen reusable profiles for OpenCode V2. This is a candidate configuration, not an active OpenCode configuration. It is intentionally outside automatic discovery paths. Do not copy it into an existing configuration until version and plugin compatibility are verified. BAO-01 governance PR #139 remains an independent dependency; review before adoption.

Static candidate validation (no agent activation or model calls):

```sh
python scripts/test_bao_agents_v2.py
```

This checks the documented V2 agent/rule schema subset, all 13 names, ordered-rule outcomes for synthetic secret/path canaries, default deny, director-only registered subagents, scoped edit approvals, and no shell/MCP/external-directory grants. It is not a substitute for checking effective runtime permissions.

## Luna High pilot (BAO-04L)

All thirteen profiles explicitly select `openai/gpt-6-luna#high` (V2 agent-level selector, not a root default). The OpenAI provider is a candidate, not a claim about the operator's authenticated account. No model alias, Fast variant, or alternate reasoning level is allowed.

Before activating, run the following from an isolated checkout:

```sh
opencode --version
opencode --help
opencode models --help
python scripts/test_bao_agents_v2.py
```

If supported by the installed CLI, list models with `opencode models` and check the exact provider/model and the High variant against the effective catalog. Do not assume that provider discovery verifies the variant or that authentication implies a spending authorization. If the installed provider ID differs, make an independently reviewed local copy with the same confirmed Luna model and High variant for every profile; never silently substitute a model. Stop if unavailable.

OpenCode V2 and OMO are separate configuration layers. For the pilot, use native named-agent delegation only. Inspect OMO's effective configuration for the installed version, including primary UI overrides, agents, categories, model chains and built-in agents. The documented OMO `runtime_fallback: false` disables runtime fallback, but does not alone prove all model routing is pinned. Do not enable OMO delegation unless every reachable route is confirmed to use the identical Luna High model, with no alternate chain; otherwise test native OpenCode without the plugin in the isolated environment and mark OMO blocked. Never change personal/global OMO settings. No new MCP permissions.

After operator approval of inference budget, select `bakata-director` explicitly and execute the read-only smoke below. Record actual per-session provider, model and variant from runtime metadata (not the agent's own claim), permission outcomes, and cancellation behavior. Start sequentially; only raise to a maximum of three concurrent specialist tasks when the installed runtime enforces that limit. Do not treat prompt limits or step counts as hard quotas.

Acceptance: all 13 profiles resolve to the same confirmed model and High variant; director/CTO/QA smoke proves independent delegation and permission canaries; then exercise the remaining profiles in bounded read-only tasks to verify actual runtime selection. Missing evidence, unexpected model, external access or fallback means BLOCKED. Production, Git writes and shell remain outside the approved agent permissions.

References: https://opencode.ai/docs/models/ ; https://opencode.ai/docs/agents/ ; https://omo.dev/docs

## Activation checklist (operator)
1. In the actual installation run `opencode --version`, `opencode --help` and inspect installed OMO version and its documented configuration locations. Do not expose auth files, tokens, environment values or provider credentials. If V1 or an unsupported edition, stop; adapt the profile using the corresponding documented permission schema and independently review it. Do not let unknown fields silently weaken permissions.
2. Use a disposable clean checkout/worktree on a dedicated branch, with only tracked sanitized code and fixtures. No customer records, environment secrets, provider credentials, production connections, host mounts, personal files, or inherited write-capable MCP servers. Use an isolated account/container where feasible. Do not install new packages or initiate model requests without authorization; inference may incur cost.
3. Inspect all effective project/global configuration, plugin overrides and saved permissions before enabling. Back up local config privately. Merge only the named agents from `agents.v2.json` into an isolated V2 configuration; never overwrite existing settings. No default-agent switch, unrelated model changes, plugin changes, connector additions, scheduling or automatic production action. Keep the explicit Luna High pin described below.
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

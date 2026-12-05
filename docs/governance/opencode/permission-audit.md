# BAO-04 candidate permission audit (static only)

This audit belongs to a stacked change based on PR #141. It does not modify or
activate that PR's branch. `scripts/test_bao_agents_v2.py` checks the
candidate against the published OpenCode V2 config/permission shape and
simulates ordered permission matching using synthetic paths only.

Sources checked: [OpenCode config schema](https://opencode.ai/config.json),
[V2 permissions](https://opencode.ai/docs/permissions/),
[V1 agents](https://opencode.ai/v1/docs/agents), and
[V1 permissions](https://opencode.ai/v1/docs/permissions).

## Schema comparison

- V2 config uses plural `agents` and agent `permissions` as ordered
  `{action, resource, effect}` rules. V2 action names include `shell` and
  `subagent`; the PR candidate uses that shape.
- V1 documentation uses singular `agent`, per-agent `permission`, and
  `bash`/`task`. The V2 file is not an activation config for the locally
  installed OpenCode `1.18.30`; do not enable it there.
- OMO is a separate plugin schema/config surface. A cached OMO package is not
  proof that these profiles are loaded or that effective permissions match.

## Static findings

The candidate has 13 agents: one primary director and 12 specialists. Each
starts with an all-action deny; explicit reads are path-scoped. Static
canaries found that `**/qa/reports/**` did not cover the root-relative
`qa/reports/...` path under V2 whole-value wildcard matching. The candidate now
adds explicit root-relative read/edit denials for that directory in each of
the 13 profiles. The director's
subagent allows exactly the 12 registered specialist IDs; specialists have no
subagent allow. Backend/frontend edit paths resolve to `ask`; other paths and
QA edits resolve to `deny`. Synthetic canaries cover secret-like paths,
database files, uploads, QA reports, `.git`, shell, external directories,
MCP and Code Mode. The local evaluator is a reproduction of documented V2
ordered matching, **not** a runtime/effective-permission test.

No prompts, models, active config, credentials, or provider connections are
changed. Real permission checks, rejection/cancellation, recursion and
isolated delegation remain pending an authorized OpenCode V2 installation
and inference budget. Independent review is required before adoption.

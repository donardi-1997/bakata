# BAO follow-up status — 2026-12-02

Snapshot recorded during work on PR #143. This is a public status note, not an
acceptance or authorization. Public PR references below contain no private
board links or business/customer data.

## Implemented in PR #143

- v1 JSON Schema files for tasks, deliverables, handoffs, evidence, approvals.
- Offline duplicate/revision/review-conflict checks and synthetic fixtures.
- BAO-05 snapshot report projection; no source connector, scheduler, or claim
  that a ChatGPT task ran.
- BAO-06 ephemeral mock acceptance suite; no Agent Hub service or adapter.
- CI invokes all three suites and parses the five JSON schemas.

Local results on this worktree: contract tests **5 passed**, report tests
**4 passed**, mock acceptance tests **8 passed**, all five schemas parsed,
`git diff --check` passed. These prove synthetic invariants only.

## Review and CI observed

At time of inspection:

| PR | State | CI | Independent review |
|---|---|---|---|
| #139 governance | Open | checks success; deploy_dev skipped | None |
| #141 opt-in agent profiles | Open | checks success; deploy_dev skipped | None |
| #142 Agent Hub ADR | Open | checks success; deploy_dev skipped | None |
| #143 contracts/report/mock | Open | SHA `8b533783ee597bdb7f4c597be649074535758d10` in progress; BAO-specific step passed | None |

The #143 workflow's BAO-specific acceptance step completed successfully;
the overall workflow was still running pre-existing checks when last queried.
Keep all PRs unmerged pending independent review and final checks. CI for pull
requests does not meet the workflow's push-to-main deploy condition.

## Environment and authorization blockers

- Local CLI reports OpenCode `1.18.30`; cached `oh-my-opencode` package reports
  `5.1.90`. The effective profile permissions and compatibility of PR #141's
  V2 configuration have not been verified in a V2 runtime. No actual
  delegation test or inference run was made.
- A global OpenCode config file exists, but resolved config output could not be
  safely parsed into a redacted summary here. Do not treat the cached OMO
  package or connected LSP MCP as proof that the proposed agent profiles are
  active.
- `google-drive` appears in the local MCP list, but its MCP resource list was
  empty in this session. The BAO board and its authorization/revisions were
  therefore unavailable. The visible OpenCode automation registry was empty;
  that does not establish whether an external daily report exists.
- No independent PR reviews were present. Daily report scheduling/access and
  source results remain unverified.
- REL-01/MVP acceptance and specific implementation authorization remain
  prerequisites for service work. The mock tests do not satisfy those gates.

## Minimum human actions

1. Independent reviewer examines #139, #141, #142, and #143; do not self-accept.
2. Owner supplies authorized read access to the BAO board and identifies the
   existing daily report/schedule, if any.
3. Provide an authorized OpenCode V2 test environment and confirm model-call
   budget before any real delegation test.
4. Record MVP acceptance and separate REL-01 authorization before authorizing
   Agent Hub implementation beyond this mock-only test harness.

No merge, deployment, provider contact, paid call, campaign, order, or cloud
operation was performed.

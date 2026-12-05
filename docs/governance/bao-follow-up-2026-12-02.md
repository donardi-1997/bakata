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

## Addendum — final CI snapshot (2026-12-02)

This addendum supersedes only the CI state above; the earlier table remains a
historical snapshot of what was known at that time.

| PR | Current state | Verified CI | Independent review |
|---|---|---|---|
| #139 governance | Open | Not rechecked in this addendum | None observed |
| #140 MVP release audit | Open | Not rechecked in this addendum | None observed |
| #141 opt-in agent profiles | Open | Not rechecked in this addendum | None observed |
| #142 Agent Hub ADR | Open | Not rechecked in this addendum | None observed |
| #143 contracts/report/mock | Open | Run `46883799632`, SHA `52f34f647c2a2af40635cc338a32dabc93a53d2c`: success; `deploy_dev`: skipped | None observed |
| #144 permission canaries | Open | Manual run `46885736025`, SHA `70ce5f0413278b0500fe0d192136b8c017e4f00e`: success; `deploy_dev`: skipped | None observed |

The duplicate manual run `46885695345` for #144's SHA was cancelled. The
successful #144 run was `workflow_dispatch`, not a push to `main`. Its static
canary step passed, but this does not establish effective V2 runtime
permissions or real delegation. No PR is accepted or merged by this report.

Unchanged blockers: authorized Drive access and the existing report/schedule
remain unverified; independent review is still required; no authorized V2
runtime or inference budget was provided; and REL-01/MVP acceptance plus
separate Agent Hub authorization are not evidenced. Do not activate profiles,
run provider-backed delegation, or implement/deploy Agent Hub based on these
CI results.

### Follow-up validation of this status update

The documentation commit `4f958c33d684ea2e7cefe5d1ac0a8a231c823a50` was
validated by pull-request run `46887684241`: `checks` **success** and
`deploy_dev` **skipped**. This validates that commit's CI only; it does not
change the review, Drive, V2 runtime, or REL-01 blockers above.

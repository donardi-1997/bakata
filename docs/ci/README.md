# BCI — Bakatá Continuous Integration

## BCI-01 — Baseline (2026-12-02 UTC)

Read-only inspection at main `0a7b7e8bdaf95ad6a48e570a790a908cf36f6030`.
12 existing workflows; 1,293 runs reported by the API at inspection, not billed minutes.
The protected branch exposed required context `checks`; the detailed branch
protection endpoint returned 403 and the visible rulesets list was empty.
Do not change protections or deploy as part of these phases.

The sanitized [baseline](bci-baseline-2026-12-02.json) contains two distinct
non-random samples from GitHub REST Actions; run IDs can be inspected at
https://github.com/donardi-1997/bakata/actions/runs/<ID>.

| Sample | Runs | Result | Elapsed sum |
|---|---:|---|---:|
| RC2 PR #138, 1e46ca5 | 11 | 11 success | 1,390 s |
| Latest 15 main runs at inspection | 15 | 4 success, 11 failure | See metrics |

RC2 ran in parallel: latest completion after 468 s. Dropify (468 s),
Foundation (447 s), dashboard browser (299 s) account for 1,214/1,390 s.
PR #138 changes all 12 workflow files (including action upgrades), so its
path-triggered suites are not representative of a typical narrow PR.
Three inspected failed main runs (46686050799, 46680944553, 46661956946)
had successful checks and failed deploy_dev; cause not established for all
failures. Latest inspected main run 46869930218 passed both jobs.
Dropify run 46914416452 failed in the catalog/SQLite/coordinator rehearsal;
later run 46919736886 passed.

Run locally, without network or credentials:
```sh
python3 -m unittest discover -s scripts -p test_bci_metrics.py -v
python3 scripts/bci_metrics.py docs/ci/bci-baseline-2026-12-02.json --sample rc2-pr-1e46ca5
python3 scripts/bci_metrics.py docs/ci/bci-baseline-2026-12-02.json --sample main-last-15
```

Optional read-only refresh with authenticated GitHub CLI:
```sh
gh api 'repos/donardi-1997/bakata/actions/runs?branch=main&per_page=100' > /tmp/bci-runs.json
python3 scripts/bci_metrics.py /tmp/bci-runs.json
```
For larger samples collect all pages before analysis; don't commit raw API
payloads, tokens, actor data or logs. Script rejects duplicate run IDs;
incomplete runs are counted but excluded from elapsed totals. REST
created_at to updated_at includes queue/overhead and can include reruns.
It is neither job execution time nor billed minutes. Use billing reports
for monetary estimates and job timestamps for runner utilization.

## BCI-02 — Workflow audit

New independent `bci-workflow-audit.yml`: PRs touching workflows or BCI
files, plus manual dispatch. Read-only token, no stored credentials,
OIDC, AWS or deployment. Pinned checkout and actionlint v1.7.12 with Go
module checksum verification. Validates all workflows, not just changed
ones. Includes an invalid dependency negative control. No blanket
ignore rules. ShellCheck and Pyflakes integration deliberately disabled
for this initial structural gate; inline shell/Python quality is a later
task. Static checks do not prove action provenance, IAM or runtime safety.

Local equivalent (Go installed):
```sh
GOSUMDB=sum.golang.org GOPROXY=https://proxy.golang.org go install github.com/rhysd/actionlint/cmd/actionlint@v1.7.12
"$(go env GOPATH)/bin/actionlint" -shellcheck= -pyflakes=
```
If GOBIN is set, use that directory. A lint failure is evidence to fix,
not permission to weaken the gate. No required-check setting is changed.

## BCI-03/04 — Dependency pilot and impact shadow

See [dependency migration](dependency-migration.md) and [impact shadow](impact-shadow.md). A separate PR workflow exercises the locked npm cache pilot and emits a conservative impact plan without controlling existing suites. No legacy workflow migration or measured savings is claimed.

## BCI-05/06 — Parallel foundation shadow

See [parallel foundation and strict gate](parallel-foundation.md). Three independent runner lanes preserve the legacy test bodies, with a fourth parity job and an always-evaluated aggregate. Existing CI and branch protection remain unchanged; cross-workflow aggregation and production cutover are pending.

## BCI-07/08 — Offline release/security contracts

See [release and security](release-security.md). Offline promotion evidence validation always returns NO-GO; a separate read-only workflow validates security contracts. Actual CD cutover, environment/IAM settings and BQI integration remain pending.

## Deferred BCI roadmap

| Stage | Scope |
|---|---|
| BCI-03 follow-up | Integrate locked cache action; verify WooCommerce ZIP, Python emulator lock and MariaDB digest |
| BCI-04–06 follow-up | Compare representative shadow runs; aggregate specialized workflows and promote required gate |
| BCI-07 follow-up | Authenticate evidence, implement actual CD and rollback after BQI |
| BCI-08 follow-up | Verify effective OIDC trust, environment controls and action provenance |
| BCI-09 | Cancel superseded PR checks, never active deployments |
| BCI-10–12 | Job metrics, dependency updates, regression acceptance |

Foundation and Dropify already cancel obsolete PR jobs. The nine other
validation workflows lack that guard at the inspected base. Preserve
existing safety coverage, including backup restore, browser privacy and
research isolation. Keep PR #138 and BQI independent; integrate later.
The proposed audit does not change any of the 12 existing workflows.

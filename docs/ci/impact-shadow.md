# BCI-04 — Change impact, shadow phase

The new BCI workflow runs on PRs to main and manual dispatch. It reads
PR base/head SHA from the event JSON, uses a three-dot Git diff with
rename detection disabled (old and new names both included), validates
paths and publishes an advisory plan to the GitHub step summary.

| Change | Proposed suites |
|---|---|
| Markdown under docs, README.md | Foundation |
| Bakatá theme | Foundation |
| qa/ | Foundation + research browser |
| BCI scripts/docs | Foundation; separate dependency pilot |
| Shared code, scripts, workflows, infrastructure, unknown | All 11 |
| Missing history/event, empty diff, malformed/oversize input, manual | All 11 |

Foundation is always included. The QA dependency pilot is selected on
lock changes, BCI changes or conservative fallback. No existing job is
skipped because of this plan; the optional pilot does not affect release
eligibility. The manual publication workflow is intentionally excluded
from the suite list: no planner output can authorize deployment or
publication. Existing path filters and required check checks are unchanged.

Use this shadow output to compare actual versus proposed suite runs across
representative PRs. Before BCI-05/06, build and review transitive dependencies,
add a stable aggregated required check that rejects missing/failed applicable
jobs, and keep a full validation route. Unknown files must remain full CI.
Do not enable selective execution until negative tests and comparison prove
it does not omit required safety checks.

Local tests:
```sh
python3 -m unittest discover -s scripts -p 'test_bci_*.py' -v
python3 scripts/bci_dependencies.py
python3 scripts/bci_impact.py --event workflow_dispatch
```

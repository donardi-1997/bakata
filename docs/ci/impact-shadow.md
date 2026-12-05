# BCI-02 — Conservative affected-suite planning

`scripts/bci_impact.py` is an advisory planner. It classifies changed paths,
includes recognized transitive browser/theme dependencies, disables rename
detection so both old and new paths are considered, and falls back to every
Full CI suite when the diff is empty, oversized, invalid, unavailable or
ambiguous.

| Changes | Advisory selection |
|---|---|
| Markdown outside `docs/ci` | `offline_contracts` |
| Bakatá theme | `offline_contracts`, `browser_catalog`, `browser_commerce` |
| Known browser test | `offline_contracts` and its catalog, commerce or admin suite |
| BCI/workflow/security/infrastructure/plugin/script/service/Compose or QA dependency | All six Full CI suites |
| Unknown browser path, mixed shared/narrow changes, missing history or malformed diff | All six Full CI suites |

The local command `python scripts/bci.py affected` reports this plan and runs
Fast checks for recognized narrow changes. A broad/unknown plan dispatches
Full CI. The planner is not a required check and never supplies an `if` or
`needs` value to the protected workflow. Module selection therefore cannot
create a false green or skip a required suite. Full CI is mandatory for every
merge/deploy regardless of the advisory plan.

Negative tests cover dependency changes, shared/unknown paths, invalid paths,
renames/deletions and unavailable history:

```sh
python3 -m unittest discover -s scripts -p 'test_bci_impact.py' -v
python3 scripts/bci_impact.py --paths qa/checkout.mjs
```

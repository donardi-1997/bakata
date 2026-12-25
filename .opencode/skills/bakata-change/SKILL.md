---
name: bakata-change
description: "Trigger: implement, fix, change code, open a PR, merge, CI failed, integrate to main. Take a Bakatá change from branch to main with evidence at each step."
---

# Bakatá change to main

## Activation Contract

Use for any change to files of this repository. Not for reading or answering. Production steps have their own skills.

## Hard Rules

- Start from the current `origin/main`, in your own branch and worktree.
- One purpose per PR, about 400 changed lines. A change of `.github/workflows/ci.yml` goes alone, with its digest in `docs/ci/required-step-manifest.json`.
- See the test fail before the fix. A test must fail again without the fix.
- Never weaken a check to pass it. Never retry a failure you have not explained.
- Merge only with the owner's authorization, and only the exact commit that CI approved.
- PHP lint, valid JSON, Compose configuration and, when it applies, a start-up test pass before merging. CI runs them all; locally, `python scripts/bci.py domain php`, `docs` or `compose`.
- "Merged" is not "deployed", and neither means "visible to customers". Say which one is true.

## Decision Gates

| Situation | Action |
| --- | --- |
| Data, permissions, public contracts, concurrency, delivery, or no test would notice | High risk: independent check before the PR |
| It looks like an outside failure (`error: 503`, `curl: (22)`) | `python scripts/bci.py rerun <run>` classifies it; with `--apply` it reruns the failed jobs once |
| A test failed | Reproduce it locally, then fix |
| The local result differs from CI | Compare the data first: samples are not CI fixtures |
| Another agent has the file | Coordinate with the `bakata-agent-bus` skill |

## Execution Steps

1. Read the row of the area in `docs/README.md` and only the documents it names.
2. Write the failing test, the change, and the documents it makes false.
3. `python scripts/bci.py fast`. Try visible changes in a real store with the `bakata-sandbox` skill.
4. Commit, push and open the PR: what changes, what was checked, what was not.
5. In the background: `python .opencode/skills/bakata-change/assets/ship.py <PR>`. It waits for the CI of that commit, merges it, and waits for Full CI on `main`. It stops at the first problem.

## Output Contract

Report the PR, the merged commit, the Full CI run, what was not checked, and what remains for the owner.

## References

- `references/subagents.md`: when to delegate and how to hand off.
- `references/windows.md`: traps of this machine.

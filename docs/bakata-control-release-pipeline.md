# BCO-04 — release preparation

First stage of Bakatá Control's pipeline. It is deliberately **plan-only**:
no AWS credentials, OIDC, SSM commands, host changes or deployment authority.
Reuses BPR's run-bound provenance validator rather than weakening or copying
its CI gate. A candidate must be a full SHA on fetched main; the newest exact
main Foundation push/manual run must pass all seven required jobs. Older
success, PR-only success, missing and skipped jobs are not accepted.

After merge, use Actions → Bakatá Control release preparation → Run workflow
on main. Choose production or qa and full candidate SHA. The JSON artifact
records target, SHA, CI run and attempt, pending requirements and NO-GO.
A successful workflow means only that the CI evidence passed, not that a
release occurred. A failing CI gate still produces a diagnostic artifact.
QA is marked paused until the owner aligns environments. Production follows
the existing reviewed operational route; no bypass of existing BPR policy.

Next: consume this plan and immutable BPR artifacts in the dashboard; attach
authenticated target-bound observations and release receipts, dedicated
environment-protected adapters, backup/restore proof, approval, lock and
rollback. Do not treat GitHub Actions status or the plan artifact as deployed
state. No physical renaming or cloud resource creation in this PR.

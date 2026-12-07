# Workflow audit — 2026-12-07

Baseline: main @ 1ba5c1e8b7d20c48a25ab93aeab27fef7d00afff. Reviewed the 33 workflow definitions by inventory, triggers, permissions, action references, runner bounds and artifact/concurrency settings; inspected selected high-risk implementations in full. This is static review, not evidence of live AWS permissions or production readiness.

## Changes in this candidate
- Research image publisher: job-scoped OIDC, serialized publishing, mandatory pre-reviewed MariaDB manifest digest and WooCommerce ZIP checksum. The WooCommerce download locator is still mutable, but mismatching bytes are rejected. If it changes, a new reviewed checksum is needed; prefer a versioned locator in a subsequent approved release. Existing openCode branch restriction and IAM trust are unchanged. No AWS operation was invoked.
- BCI security guard: remove the legacy workflow-level OIDC exception, add positive and negative tests.
- BPR verification and QA consumer: require successful upstream runs from the same repository, main, and the expected trigger.
- Dropify visible panel and Control portal: cover shared actions, dependencies and the export browser test in PR/push path filters.
- Lightsail validation: deduplicate paths, pin Windows runner generation, install locked npm packages without lifecycle scripts.
- No change to release gates, production permissions, QA lifecycle authorizations, or Full CI required-check names.

## Inventory and disposition
| Family | Files | Review disposition |
| --- | --- | --- |
| Foundation | ci, bci-nightly | Keep Full CI and diagnostic Lighthouse; existing actionlint and security guard. Investigate runner minutes and flaky browser evidence before optimization. |
| Governance / harness | bao-agent-validation, bth-harness | Keep scoped offline validation; retain PR cancellation. |
| Promotion | bpr-promotion, bpr-release-artifact, bpr-release-handoff, bpr-qa-consumer | Harden upstream checks in last two; no execution enabled. |
| QA validation | bqi-lightsail-validation, bqi-qa-recovery-catalog-offline, bqi-qa-validation | Improve Lightsail; retain offline boundary. |
| Catalog | dropify-catalog-validation, dropify-visible-panel | Expand panel trigger coverage; retain matrix. |
| Control | ops-control-validation, ops-portal-preflight-validation, ops-portal-validation, ops-release-plan | Expand portal trigger coverage; preserve plan-only operations. |
| QA lifecycle | qa-backup, qa-deploy, qa-destroy, qa-provision, qa-start, qa-stop | Preserve main-only, explicit authorization, distinct environments and shared lifecycle concurrency. No execution. |
| Research | research-aws-validation, research-credential-delivery, research-credential-validation, research-dashboard-browser, research-history-scale, research-image-publish, research-local-lab, research-pilot-readiness, research-receipts-validation, research-retention-scale | Harden publisher; retain synthetic/offline validations. |

## Evidence and remaining work
Recent main history sampled 30 runs: 28 success, one in progress, one failure. Failed run 47711770932: browser_admin failed at administrator intelligence preview; aggregate checks failed correctly. No automatic retry added (would mask defects). Inspect logs and reproduce before changing that test.

Existing workflows use full-SHA action references, explicit permissions and job timeouts. Multiple versions of pinned actions remain; consolidate only after compatibility review. Review actual GitHub environment protections, AWS IAM trust and permissions, dependency vulnerability scans, artifact consumers and historical execution minutes. Do not activate publishing from main or change IAM trust without explicit approval. This candidate must pass Full CI, including actionlint and BCI policy tests, prior to merge. Publisher changes on main do not automatically update the existing openCode branch.

## Follow-up — performance and supply chain

Original PR head passed five workflows. Main advanced six commits; candidate updated without overwriting main changes. Historical failed admin run was a navigation race (0 cards before DOM ready), already fixed by fb90f185; no retry introduced.

Baseline main run 47857416381: successful Full CI jobs consumed 853 runner-seconds (14m13s), excluding skipped serial jobs. Critical lane browser_commerce 222s; store_runtime 181s; browser_admin 145s; backup_restore 130s; browser_catalog 112s; offline_contracts 52s; aggregate checks 11s. End-to-end run elapsed 257s including scheduling. This is one sample, not a savings estimate.

Updated composite cache actions to upstream v6.1.0 (Node 24, exact commit 55cc8345863c7cc4c66a329aec7e433d2d1c52a9). BTH cache writes restricted to protected main; exact lock keys retained; no required suite removed. Added dedicated npm advisory audit against the committed lock, without install or lifecycle execution. The advisory service may be unavailable; failure is visible, not a clean result. This does not yet scan Python, container images or WordPress plugins, and does not replace the Full CI gate. Scheduled weekly and triggered on relevant PR/push changes.

## Follow-up — BQI naming contract

Run 47860147064 failed because the new dependency scanner used the reserved `qa-*` filename namespace for AWS lifecycle mutations. Rename it to `security-dependency-audit.yml` instead of weakening the QA guard. Explicitly trigger BQI validation when the scanner changes. Extend the existing QA automatic-trigger guard to reject schedule, workflow_call, pull_request_target and repository_dispatch in addition to the existing triggers. The original npm audit run 47860147229 succeeded; the renamed candidate requires fresh CI evidence.

# BBR second remediation dossier

Status: candidate, NOT APPROVED. Independent audit baseline 98a8d7743a6ce2fa90f77c7693a5194195315c51. Review the final pinned candidate after stress and fast validation; do not substitute branch HEAD for that SHA.

| Finding | Implementation | Evidence / remaining gate |
|---|---|---|
| BBR-67 / FS-01 | 0e8f2b11 POSIX dirfd/no-follow; 844d83d7 Windows directory handles; b77889b3 share access fix | 87e19833 Windows atomic tests 5/5; 9f78f18c import tests 13/13 each OS. Review moved POSIX directories, ancestor substitution, lock/read/unlink custody and trusted-writer boundary. |
| BBR-68 | 2d478a33 removes replace fallback | Atomic tests reject unsupported link and preserve existing target. Independently test synchronized competing writers. |
| BBR-69 / EXPORT-01 | 1982cf41 fixed status-only export | b23ca48a publication suite 18/18 each OS; no free text transmitted. Review metadata and document loss of technical reply detail. |
| BBR-70 | f0f7bcea strict remote integer identities | 843d1b49 transport suite 7/7 each OS. |
| BBR-71 / REC-01 | 34b0e5ce proven spawn PermissionError classified pre-send | b23ca48a tests retry; ambiguous failures remain blocked. Review crash windows and evidence retention. |
| BBR-72 | 7bc5f711 configurable synthetic root; 766159f3 preserve failure evidence; 22fe20ae bounded ENOENT retry | Before fix 158 PASS, 1 FAIL, 41 not run in 200-round stress; parent present and one message after failure. f6a691a5 deterministic tests 5/5 each OS. Post-fix 200-round stress pending. Root cause not proven. |
| BBR-90 | 19318d36 recovery/migration runbook | Documentation only; no live recovery or migration. |

## Independent review requirements

Reevaluate all original fourteen findings and all second-audit discoveries. Inspect exact diff and run adversarial synthetic tests independently. Verify retry deadline, parent identity, no lock stealing, no duplicate publication, failure evidence, and Windows/WSL behavior. Assess ACL preflight limitations and remaining TOCTOU explicitly. Recheck authoritative CI wiring and required-step manifest. Do not claim real GitHub account/repository permission evidence from mocks. AUTH-02 remains an operational gate.

## Integration gates

1. Record post-fix stress results with exact SHA.
2. Run consolidated BCI fast on pinned candidate.
3. Independent audit with explicit finding dispositions; resolve blockers.
4. Full CI only on final integration candidate before merge.
5. Separate authorization for any live migration, real remote repository or transport activation.

No AWS, PROD, TEST, SSM, live BAB, or real remote messages are authorized. No new paid model is required. See bbr-validation-20261217.md and bbr-mutex-recovery.md for evidence and operational limits.

Post-fix stress evidence: operator ran exact 22d50195c8e325f00f5be477691bafb4724ab616 in Windows TEMP with WSL, five complete cycles, 100 imports and 100 publications, 200/200 PASS, zero failures. Local stress gate satisfied; independent review and consolidated BCI fast remain pending. No proof of underlying DrvFS cause or observed retry count.

Consolidated fast evidence on exact 23cd6aadcd9c1a98e0119865c8e973bdac656cb0: BBR 55 PASS/3 SKIP (10.594s), BCI modules 66 PASS/5 SKIP/0 FAIL (65.02s), static dependency/security checks, 88 required steps and eight lanes, design/header checks passed; both compose config commands returned without visible errors. Explicit final exit code not captured. Legacy security exceptions remain NO-GO for migration. Independent review pending; no Full CI or live activation.

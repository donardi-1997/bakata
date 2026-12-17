# Third audit remediation

Audited SHA: 40104cd9b8444d555815eb93f6da91b12c0fd8f8. Operator-provided independent summary: NOT APPROVED for integration. Full report and probe are retained on operator machine, not independently inspected here.

BBR-RACE-01 OPEN: parent replaced immediately before successful guard.mkdir; acquisition and release occurred in replacement directory. Existing identity validation only handles ENOENT.
BBR-FS-01 PARTIAL: POSIX moved-directory probe on DrvFS failed closed with ENXIO; neither exploitation nor immunity established.

Acceptance gates:
- Validate parent identity on successful acquisition before yielding; reject replacement, links and reparse points.
- Do not remove a guard through an unverified replacement path; preserve ambiguous custody for offline recovery.
- Test successful mkdir after parent swap, swap before release, unchanged parent, ENOENT retry, and existing guard.
- Assess native POSIX dirfd movement and Windows directory pinning separately; document cooperative trusted-writer boundary.
- Review full auditor report before final disposition of all findings.

Independent evidence reported: 200/200 stress, Windows 55 pass/3 skip, WSL 57 pass/1 skip, BCI fast exit 0, 88 required steps/eight lanes. No Full CI, real transport, live BAB or production activity. Effective ACL and real identity/permissions remain operational gates.

Local remediation evidence: cdf8ea06 verifies parent identity before and after successful acquisition and before release, captures guard identity, preserves ambiguous guards. f0b3551d adds successful mkdir parent swap and parent/guard replacement before release tests. Operator reports Windows 8/8 (0.400s), WSL 8/8 (0.323s). Specific reproduced defect mitigated locally; path-based check/use windows remain. Do not claim hostile-writer containment. Native POSIX and Windows handle semantics require separate assessment before further changes.

Windows structural custody: 4fddfe97 pins existing parent ancestors across mutex lifetime; 7109d3f8 platform-specific tests Windows 5 PASS/4 SKIP (0.392s), WSL 8 PASS/1 SKIP (0.324s), zero failures. Native Windows prevention verified locally; cross-platform concurrency and native POSIX descriptor semantics remain pending. POSIX descriptors do not prevent directory relocation; do not claim hostile-writer containment.

POSIX descriptor custody: 6116ed59 and 33b0ac43 validated by operator: Windows 5 PASS/4 SKIP (0.420s), WSL 8 PASS/1 SKIP (0.314s). No failures. Focused tests only; ancestor traversal and cross-OS stress pending. Descriptor-relative operations do not prevent relocation or guarantee protection against hostile local writers.

Ancestor traversal b4c4df37: Windows 5 PASS/4 SKIP, WSL 8 PASS/1 SKIP. Link regression edc19bf0: Windows 5 PASS/6 SKIP (0.399s), WSL 10 PASS/1 SKIP (0.325s). Both new link rejection cases passed on WSL. Initial parent creation remains path-based; no hostile local writer containment claim. Next gate: complete BBR suite and 200 cross-OS synthetic races before independent review.

BBR-105 integral operator validation at exact 0e104c0ac7cd9843b405e5ff1510cb83795f301b: Windows 64 discovered, 55 PASS/9 SKIP, 11.331s; WSL 64 discovered, 62 PASS/2 SKIP, 5.701s. Five synthetic TEMP cross-OS probe cycles each 40/40, total 200/200 (100 import, 100 BAB publication), no observed failures. No real remote transport or operational BAB exercised. Next gate BCI fast and independent review; residual path-based initial parent creation and trusted-writer boundary remain explicit.

BBR-106 operator BCI fast at exact 3c29e80a386d02172705b2fe9fcc62b93a7d33ae: exit 0, BBR 55 PASS/9 SKIP, BCI modules 66 PASS/5 SKIP/0 FAIL (62.80s), 88 required steps and eight validation lanes, static dependency/security/design/header/compose checks passed. Legacy security exceptions remain NO-GO for migration. Fourth independent review required before Full CI; no operational activation authorized.

Fourth independent audit, operator summary, exact d4f906f0066a71a49919a84c33aff0f44014eecc: NOT APPROVABLE. Previous critical-section parent substitution defect closed on native POSIX and Windows; DrvFS aborts before yield but residual guard observed in substituted parent. New blocker: initial Path.mkdir(parents=True) creates missing components through symlinks/junctions outside root before validation, reproduced on native POSIX, DrvFS and NTFS. Windows 55 PASS/9 SKIP; native WSL 62 PASS/2 SKIP; stress 200/200; fast exit 0; targeted DrvFS mutex 8 PASS/1 FAIL/1 SKIP. Full CI not run. Full report and probes remain operator-local and not independently inspected here. Proposed next gate: inventory file_lock callers, require existing validated parent, test missing components behind links, investigate DrvFS residual guard. No activation or integration authorized.

Fourth remediation: e9f056c4 removes initial path-based parent mkdir from file_lock; existing initialized parent required. a3b326a0 adds missing-parent and redirected missing-component tests; 78d37c4c corrects expected Windows ValueError without changing runtime. Operator exact 78d37c4c: Windows 7 PASS/6 SKIP (0.441s), WSL DrvFS 12 PASS/1 SKIP (0.345s), zero failures. External directory emptiness asserted on both platforms. Native POSIX confirmation and independent ratification pending. DrvFS residual guard finding remains open; obtain original auditor probe before choosing remediation.

BBR-112 operator reproduction at exact 43edab493c306c10fa0f9e19694d36c4fa4b7eab using original auditor probe with only import path changed: 10/10 DrvFS parent swaps, 0/10 critical-section yields, 10/10 replacement-parent residual guards, 0/10 original-parent guards; all RuntimeError mutex parent custody changed. Do not auto-remove ambiguous guards. Native Windows handle pinning or a restricted native-Windows writer topology must be evaluated before further changes; no silent loss of cross-OS contract. Full CI remains blocked.

BBR-113 synthetic native Windows pin experiment at 254e6e7fc453731068aa199f11ff21a2026dca35: WSL mv while Windows handle held returned 1 (Permission denied), original directory preserved; after release mv returned 0 and moved directory exists. Feasibility only, not integrated custody proof. Next evaluate a native Windows helper holding ancestor handles for the full WSL mutex lifetime, fail closed on handshake or helper failure, and test cross-platform lifetime and interruption. No operational changes.

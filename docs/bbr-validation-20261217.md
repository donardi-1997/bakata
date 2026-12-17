# BBR candidate validation — 2026-12-17

Candidate: `b2726e9e570e75d2b07ec7c2e0b80225fb018ddb`.

Operator-provided terminal evidence: Windows BBR 28 pass, 1 skip (symlink creation unavailable), 0 fail, 4.462s; WSL BBR 29 pass, 0 skip, 0 fail, 2.418s. Both exit 0. BAB discovery under tests/test_bab*.py discovered zero tests on both platforms (Windows exit 0, WSL exit 5); no BAB regression clearance.

Cross-OS simultaneous mutex stress, Windows reparse custody, independent review, authoritative CI gate and real transport identity remain unverified. No audit findings closed by this record. Activation NO-GO. No Full CI dispatched.

## Cross-OS follow-up

Operator terminal evidence: bidirectional exclusion and cleanup PASS; synchronized import 20/20 rounds, one imported and one already-imported, one message and one receipt per round. Direct BAB race and abrupt termination remain pending.

## Direct BAB publication

Operator terminal evidence: 20/20 synchronized Windows/WSL rounds, each with one successful publication, one duplicate rejection and exactly one physical message file. Expected UUID and correlation checked; no invalid inbox messages. Abrupt termination recovery remains pending.

## Abandoned mutex

Operator terminal evidence: 6/6 synthetic checks PASS. Owner killed and waited; abandoned directory preserved; automatic takeover timed out; sentinel unchanged; explicit removal of known synthetic guard allowed acquisition and cleanup. No operational recovery authorized. Independent review and operational quiescence procedure remain required.

## Windows NTFS custody

Operator terminal evidence: 6/6 synthetic checks PASS. Clean tree accepted, junction and hard-linked receipt rejected, external sentinel SHA-256 unchanged, clean custody restored. Validator-level evidence only; end-to-end import/export and concurrent filesystem mutation limitations remain open.

## Integral custody

Operator terminal evidence: 10/10 checks PASS. Import, export, publish and reconcile rejected a preexisting Windows junction with linked custody path; external and internal file snapshots unchanged, forbidden transport never invoked. Concurrent mutation (TOCTOU) remains open.

## Under-lock regression validation

Exact candidate dcb5c529865968a4dcdf339aada7c48a795abae4: operator Windows 30 PASS, 1 SKIP (symlink creation unavailable), 7.468s; WSL 31 PASS, 3.013s. Both review-change regressions and threaded import passed. Cross-OS stress on this new SHA and import path substitution regression remain pending.

## Import substitution regression

Exact candidate e9a848e4c37452fe8b627fcf8a17c32f32959041: operator Windows 31 PASS, 1 SKIP (symlink creation unavailable), 6.739s; WSL 32 PASS, 3.110s. All three under-lock regressions passed. Cross-OS stress on this candidate remains pending. Path rechecks mitigate but do not eliminate TOCTOU; trusted local writers and restrictive filesystem ACLs are required.

## Consolidated cross-OS stress

Operator ran scripts/bbr_cross_os_probe.py at exact SHA 90213a95bda616a60eb411f55f49368da9e49141: 20/20 import and 20/20 BAB publication rounds PASS, 80 concurrent operations, unique physical messages and expected receipt counts. Synthetic only; independent review and operational identity validation remain pending.


## BBR-54 consolidated regression evidence

Operator supplied terminal output for detached HEAD `169f927d9a8cc1be8404bd83c3db0fd61ddcedbb`.

- Windows: 43 discovered, 40 passed, 3 skipped, 0 failures/errors, 9.055 s, exit 0.
- WSL: 43 discovered, 43 passed, 0 skipped/failures/errors, 4.311 s, exit 0.
- Windows skips: symlink creation unavailable, POSIX mode test, WSL-only branch. All three passed in WSL.
- ACL subprocess tests use simulated reports; actual NTFS ACL acceptance remains unverified. WSL operational identity remains prohibited. Cross-OS stress must be repeated on this candidate. BCI integration and authoritative gate remain unexecuted. No Full CI or operational authorization.

## BBR-55 cross-OS revalidation

Operator terminal output following BBR-54 checkout of `169f927d9a8cc1be8404bd83c3db0fd61ddcedbb`: `py -3 scripts/bbr_cross_os_probe.py` reported 20/20 import and 20/20 publish rounds, final PASS 40/40. Synthetic concurrency evidence only; actual ACL and operational identity remain unverified. No Full CI.

## BBR-56–59 native Windows ACL evidence

Operator synthetic directory: original probe blocked on ancestor drive root Authenticated Users CreateDirectories only. Candidate `a310937dfc9de8b585926eceed10c486834bd281` passed five-path preflight, rejected explicit Modify grant to Authenticated Users on synthetic policy, and passed after original ACL restoration. No system or operational BAB ACL changes reported. This is bounded evidence, not a complete effective-access audit. Independent review and BCI remain pending.

## BBR-60–64 integrated BCI evidence

Initial Windows fast at 187d2886 failed parallel/topology digest checks. Exact workflow comparison preserved base content except two identical BBR step insertions; manifest reconciled at `753328eeca819cac9e3f5d6ca68f8ed98231bca9` (87 to 88 required steps). Operator reported parallel 13/13, topology 5/5, contract check PASS, eight parallel and eight serial lanes. Full local fast exit 0: BBR 40 pass/3 skip, general BCI 66 modules pass/5 skip/0 fail, dependencies, security inventory, parallel contract, design, header CSS and both compose configs passed. Legacy security exceptions remain NO-GO for migration. Independent audit and Full CI pending; no operational authorization.


## Second remediation: atomic publication and custody

Operator terminal evidence: f145d86b Windows 2 pass, 2 skip, 1 fail (directory rename allowed); WSL 4 pass, 1 skip. b77889b3 Windows 3 pass, 2 skip, 0 fail after directory access mask correction. 87e19833 Windows atomic suite 5 pass, 0 skip, 0 fail (0.098s), including NTFS junctions. 9f78f18cc11a257f4d1658bb754152dc2d7f2a03 import suite Windows 13/13 (1.927s), WSL 13/13 (1.080s), including late pending directory substitution and subsequent recovery. These are operator-reported synthetic results, not independent closure. Cross-OS concurrency on revised publication, residual directory movement and custody operations, privacy and remaining regressions still require review. No Full CI or operational authorization.

Operator cross-OS probe on exact 830af59798abd1f0cc8568e28279e7afb53d98bd: 20/20 import and 20/20 BAB publication rounds PASS using the unmodified probe. This does not establish portability across all temporary directories or close hostile directory movement risks.

Second remediation evidence: b23ca48a publication tests Windows 18/18 (6.758s), WSL 18/18 (2.207s); 843d1b49 transport tests Windows and WSL 7/7. 7bc5f711 explicit TEMP probe: 20 imports and 10 publications passed, publication 11 failed in WSL guard.mkdir with ENOENT; nine rounds not run. 766159f3 instrumented probe passed 40/40 in TEMP. No mutex fix was made; intermittent failure remains open. Preserve failed fixtures and do not infer root cause from successful rerun.

504f25e5 instrumented TEMP stress: cycles 1–3 40/40 each; cycle 4 20 imports and 18 publications passed, publication 19 failed in WSL guard.mkdir ENOENT. Total 158 PASS, 1 FAIL, 41 not run. Windows-side post-failure snapshot parent_exists=true, mutex_exists=false, structural entries intact. Synthetic fixture retained. Root cause not proven; investigate same-parent transient ENOENT without recreating custody or stealing locks.

22fe20ae bounded ENOENT retry candidate: Windows 50 PASS/3 SKIP, WSL 52 PASS/1 SKIP, zero failures. f6a691a5 deterministic mutex suite: Windows 5/5 (0.375s), WSL 5/5 (0.308s). Operator evidence confirms bounded retry, persistent error rejection, parent loss/replacement rejection and no lock stealing. Real cross-OS stress after correction remains pending; root cause not proven.

Post-fix stress evidence: operator ran exact 22d50195c8e325f00f5be477691bafb4724ab616 in Windows TEMP with WSL, five complete cycles, 100 imports and 100 publications, 200/200 PASS, zero failures. Local stress gate satisfied; independent review and consolidated BCI fast remain pending. No proof of underlying DrvFS cause or observed retry count.

# Native writer boundary (BBR-116)

Status: proposed, not operationally authorized.

The DrvFS relative mkdir custody failure is reproducible. Windows ancestor handles prevented WSL rename in a synthetic experiment. A helper holding handles while Linux writes is insufficient if the helper dies independently. Prefer executing the complete mutable operation in native Windows for NTFS-backed BAB roots. Native POSIX roots retain descriptor-based execution.

## Contract
- Preserve BAB message schema, UUID, correlation, ACK and state semantics; no second bus.
- WSL clients delegate bounded typed operations, never arbitrary shell commands or Python code. Explicitly configured trusted native interpreter and checkout; no PATH fallback. Validate root mapping and identity on the native side. No secrets in command arguments or logs.
- Native process owns validation, mutex, writes and release for the entire transaction. No independent helper lifetime. Direct DrvFS mutations must fail closed, including non-CLI entrypoints; inventory all mutators before enforcement. Read-only commands remain read-only.
- No automatic retry after ambiguous termination; inspect durable custody by operation identity. Never steal abandoned mutexes. Preserve existing migration/quiescence gates.
- Detect unsupported filesystem or unavailable interop and reject; do not silently fall back to DrvFS writes. No service, network listener, AWS or production authority.

## Gates
1. Inventory CLI and library mutation entrypoints, root initialization and existing callers; assess compatibility explicitly.
2. Synthetic native subprocess roundtrip with bounded stdin/stdout, exact interpreter/script, no shell, timeout and malformed input rejection.
3. Prove parent and ancestor rename rejection during native transaction from WSL; prove interruption cannot leave a separate Linux writer running.
4. Verify replay, ambiguous completion, cross-platform concurrent writes, no direct bypass, native POSIX regression, and independent review. Full CI only after approval.

The change narrows direct DrvFS library-write compatibility; functional WSL access is intended through delegation. Do not claim equivalence until caller migration is validated. Existing operational BAB remains untouched.

BBR-119: operator synthetic transport at exact 497f90d5592d1ccfb1ed54d733944244083826a8 passed 4/4 cases from WSL to explicit Windows Python 3.10 executable: valid ping with correlated UUID and platform nt; unknown operation, duplicate key, oversized input rejected with exit 2. No BAB writes. Next gate is synthetic complete native transaction, including interruption and replay; production endpoint not authorized.

BBR-120: operator reports 10/10 isolated native transactions from WSL at candidate 36f2de83c3926661e04d132e4b3efd6802dcff6d, each with correlated UUID, platform nt, published=true, duplicate_rejected=true, released=true. Each invocation owns a separate temporary directory; no shared-root concurrency, cross-invocation persistence, or interruption recovery established. Next gate: shared synthetic root owned by native test harness, concurrent typed operations, replay and interrupted completion. No operational BAB changes or Full CI.

BBR-121: operator ran scripts/bab_native_concurrency_probe.py at exact 7c6dbb63d1fc48994712636ce7a2f859d6c6f257; exit 0, 40 requests (20 native launches and 20 WSL launches of native Python), 20 published, 20 duplicates, 20 persisted, mutex_released=true. Synthetic shared root, up to eight concurrent workers. Interruption, durable replay after ambiguous completion, and operational caller integration remain unverified. No Full CI or operational changes.

BBR-122: operator ran scripts/bab_native_interrupt_probe.py at exact d9c4ccb7b18265543512f1422496e6bd90057d5b; exit 0, 3/3 PASS for native abrupt process exits before mutex (71), after acquisition (72), after publication (73). Harness verifies abandoned guard preservation, competing writer timeout, intact record, controlled removal after child exit, and duplicate-free replay. Synthetic Windows roots only; no WSL transport interruption, power-loss durability, or operational recovery authorization established. Next: inventory external callers and integrate typed native writer operations, with transport ambiguity and bypass tests. No Full CI or operational changes.

BBR-123.1: operator git grep at candidate 6a726e0f identified direct mutable consumers in bab_workspace.py (tasks, claims, checkpoint state), bbr.py (import custody), bbr_publish.py and bbr_reconcile.py (export custody), and dev_supervisor.py (shared generic mutex and atomic JSON primitives). Collector and aggregate publisher use read-only bus operations. Original regression suites are scripts/test_bab.py, scripts/test_bab_workspace.py, scripts/test_bab_collector.py and scripts/test_dev_supervisor.py. Establish baseline before functional changes. Grep covers named tracked Python call sites, not dynamic or external callers; supervisor storage must not be silently broken by a global DrvFS restriction.

BBR-123.2 baseline at exact 3f91487d599d0b2490cfb9dd69e1e4948513155b: Windows BAB 72 pass (14.332s), supervisor 28 pass (2.177s); WSL BAB 72 pass (10.915s), supervisor 27 pass and 1 Windows APPDATA discovery skip (1.088s). All four exit 0. Total 199 pass, 1 skip, zero failures across 200 executions. WSL tests use native /tmp fixtures where applicable, not proof of DrvFS custody. Next integrate typed send receiver and client without global enforcement until remaining callers are migrated. No Full CI or operational changes.

BBR-126: operator executed scripts/bab_native_send_probe.py at exact 7a05e10fae2795f992460ec8970ed8f6af14bbf9; exit 0, direct send, duplicate rejection, broadcast, WSL delegation, single file per UUID and mutex release passed. Synthetic initialized bus only. Negative protocol/response tests, transport interruption, trusted executable/checkout and root identity verification remain open. No CLI integration, DrvFS enforcement, Full CI or operational changes.

BBR-127: exact 3e819eb25aa2dadea7508e51dae16e5705806702, native protocol unit tests Windows 6/6 PASS (0.028s), WSL 6/6 PASS (0.032s), both exit 0. Mocked transport failures and manipulated responses never retry. Real transport interruption, root identity and executable/checkout trust remain open. No operational changes or Full CI.

BBR-128/128.1: transport interruption probe failed at 26b40934 and diagnostic 70f88e9521d9e98912bcd544478bc03549af0456. Caller reached induced exit 71; native PID 9996 absent at inspection, done marker missing, stdout/stderr empty, zero messages and zero mutexes, exit 1. Evidence retained in synthetic bab-native-disconnect-i15m5p6t directory. Native survival is not guaranteed; exact termination mechanism unknown. Do not require detached service merely for survival. Next test real caller loss at pre-write, locked and post-publication phases; classify durable UUID evidence and abandoned guard separately, never automatically replay or remove guards. No operational changes.

BBR-129: exact 2eda759a1004b5393141654d976d61f0c750899e, real WSL caller loss synthetic phase probe exit 0. Before: persisted=false guard=false done=false. Locked: persisted=false guard=true done=false. Published: persisted=true guard=true done=false. Three phases classified, no duplicate records. Evidence retained bab-phase-disconnect-tqjt73o7. Primitive-level evidence only; full send transaction and agent state recovery remain open. No automatic replay or guard removal, no operational changes or Full CI.

BBR-131: exact fb1e16df1cd40c0c477c97b7456635c1d0584bcc, reconciliation tests Windows 9/9 PASS (1.068s), WSL 9/9 PASS (0.754s), both exit 0. All four statuses, physical duplicate detection, mismatched content/filename, broadcast and invalid records verified with unchanged path/content snapshots. No concurrent writer or complete send interruption coverage; agent state remains unconfirmed and replay unauthorized. Next full send transaction interruption probe. No Full CI or operational changes.

BBR-132: exact 654b4d59500a55dd68a07568445e5c51578d21fc full native send interruption probe 4/4 classified, exit 0. All done=false. Locked: count=0 recovery-required .messages.lock.mutex; published: count=1 recovery-required same guard; before-state and after-state: count=1 published no guards. Evidence retained bab-send-disconnect-dhpc7en8. Agent state bytes not independently verified; no full transaction completion claim or replay authorization. No operational changes or Full CI.

BBR-133: exact e6acf3350f5c03ad745427b4ec5227e6266ca4a6, full send state evidence 4/4 PASS exit 0. All done=false. Locked/published/before-state state_changed=false; after-state state_changed=true. Counts 0/1/1/1, guards present only first two. State bytes and timestamp/unchanged fields assertions passed. Evidence bab-send-disconnect-cdd9e01r. Interruption inside state write remains untested. State timestamps alone cannot attribute an update to a UUID under concurrency; recovery must not claim such attribution or replay a message. No operational changes or Full CI.

BBR-135: exact b013864aee4e6d28aae027a0929eba747c5dadd4, recovery preview tests Windows 8/8 PASS 1.201s, WSL 8/8 PASS 0.818s, both exit 0. Path/content snapshots unchanged; observation change simulated by mock. No repair execution authorized. Next design must account for own held guards during revalidation and prevent concurrent state/message changes; no automatic guard removal or replay. No Full CI or operational changes.

BBR-137: exact 14ae08e5238fd020cce08d9b46f90b5abdc41bf8, Windows 13 PASS 1 SKIP 2.661s, WSL 10 PASS 4 SKIP 0.917s, both exit 0. Authorized synthetic repair, repeated apply rejection, unchanged message and other files, wrong digest, changed state, abandoned guard, absent authorization and non-Windows rejection verified. Concurrent writers and interruption inside state write remain untested. Trusted root and compatible writer migration remain prerequisites. No operational changes or Full CI.

BBR-138.1: exact 5614e40aaf4c8619133c7626517c0fd1fab15d39 Windows 15 PASS 1 SKIP 3.317s exit 0. Both injected changes under held locks rejected; own guards released. Mock injection only, real process concurrency remains pending. No Full CI or operational changes.

BBR-138.2: exact 305deb96eba509b1672196f022542b3056d227d9, 20/20 native Windows two-process repair races PASS exit 0. Harness assertions establish 20 successful repairs, 20 rejected attempts, original message unchanged and unique, proposed state persisted, no remaining mutexes. Evidence bab-repair-race-jff4hml0 retained. No mixed-version or hostile writer guarantee. Interruption inside state write remains open. No Full CI or operational changes.

BBR-138.3: exact 4fcfe53eca731c325228e3511f4653e35dc104bd, Windows 5/5 process interruption boundaries PASS exit 0. Before-temp original/0 temps; after-fsync and before-replace original/1 temp; after-replace and before-unlock repaired/0 temps. All retained three guards, original unique message and blocked preview. Evidence bab-repair-interrupt-43wi2j7h retained. Process termination at controlled boundaries only, not power loss or interruption inside OS replace. No operational changes or Full CI.

BBR-139.1: exact 318ab821d9e2a7120db1f01dcd1518681772b909, Windows 11 PASS 1 SKIP 0.387s, WSL 12 PASS 0.125s, both exit 0. Synthetic manifest and file integrity checks; mocked identity substitution. No actual interpreter trust, ACL, dependency closure or execution custody established. No Full CI or operational changes.

BBR-139.4: exact 4baae58d6623ed52e6c12e93e49932a65fa2a448, Windows 14 PASS 2 SKIP 0.675s, WSL 13 PASS 3 SKIP 0.072s, both exit 0. Mocked ACL response validation and source recheck passed. Actual NTFS ACL probe, interpreter dependency trust and execution custody remain pending. No Full CI or operational changes.

BBR-139.5: exact 5765e257b29fcf569c01329726f87870fdf38742, native NTFS synthetic fixture 7/7 PASS exit 0. Baseline, untrusted Modify/Delete ACE detection, restoration after each, junction rejection and content integrity passed. Evidence retained locally under synthetic fixture bab-acl-fixture-96da14fe132648f09da7f9d9b2097948. This demonstrates ACL inspection, not effective access attempts by a separate principal or runtime custody. No operational changes or Full CI.

BBR-139.7: exact 0c0cc0a38dff1b64e82e419c321d1c7961750a6e, Windows 9 PASS 1 SKIP 0.288s, WSL 10 PASS 0.055s, both exit 0. Synthetic runtime inventory changes and unsafe paths tested; provenance, approved comparison, external dependencies and execution custody remain pending. No Full CI or operational changes.

BBR-139.9: exact e8dcaf12de26506a2460ae524cbf1eb725b41c89, Windows 20 PASS 1 SKIP 0.721s, WSL 21 PASS 0.262s, both exit 0. Synthetic approved inventory comparison and drift rejection passed. Independent provenance, runtime-wide ACL coverage, external dependencies and execution custody remain pending. No Full CI or operational changes.

BBR-139.11: exact 69f12a7ddea5048e21f317e6a32c287008f6d756, Windows 9 PASS 1 SKIP 0.013s, WSL 1 PASS 9 SKIP 0.002s, both exit 0. Mocked combined preflight coordination passed; real integrated NTFS fixture, runtime provenance and execution custody pending. No Full CI or operational changes.

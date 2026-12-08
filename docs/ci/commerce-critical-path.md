# BCI — commerce critical path, second optimization phase

Base main fbc5ddb (#300 merged). Foundation run 48126099650:
220 s first runner to gate, all required checks passed. Three browser
lanes restored the same persistent APT key and verified 11 packages
each. Chromium times: admin 19 s, catalog 19 s, commerce 37 s.

Commerce job 147689376246: 206 s. Checkout step 34.35 s, cart 23.76 s,
account 20.54 s, shop 12.74 s, product 9.41 s (step start to next step
start; includes fixtures and runner overhead). Checkout is the largest
individual test block. No claim of additional improvement yet.

## Candidate

Keep the accessibility case sequential. Run the existing positive and
negative checkout processes concurrently, same fixture configuration,
distinct browser contexts and separate report directories in a unique
run root. Each mode still exercises 320, 768 and 1440 widths in order.
No changes to checkout scripts, selectors, wait bounds, audit rules,
request interception or no-order assertions. Both processes must
finish successfully. The runner requires exact CI project/job scope
and forces localhost. Reuse the existing tested run_pair helper.
Account checks remain serial because they modify one shared customer.
Do not run checkout in parallel with cart or account fixture creation.

The required step inventory and lane graph remain unchanged. Update
workflow digest for the two identical commerce lane edits.
Acceptance: full required CI green, both checkout modes' reports
present with three successful widths each and no order submission,
no missing accessibility evidence, and measured pair timing.
If concurrency increases contention or exposes session interference,
revert the optimization without weakening assertions.


## Checkout measured; next candidate: bounded cart concurrency

Run 48127318760 at d0dd9e6: 185 s from first runner to gate; all 7
mandatory checks passed. Commerce 168 s, store runtime 145 s, all three
APT hits verified 11 packages. Checkout step 22.10 s versus 34.35 s
previously. Pair 19.07 s (positive 19.07 s, negative 18.32 s).
Logs show six successful widths, both distinct report directories
and orderSubmitted=false throughout. Observational comparison only.

Cart step took 24.63 s. Its existing run(width) uses a new guest
browser context, per-width report names, no checkout submission,
a synthetic product without stock management configured, and a
fixed-cart coupon without usage limits configured. Keep every existing
assertion and viewport; allow at most two contexts simultaneously only
in the two exact isolated commerce CI lanes. Use allSettled to join
all children before closing the browser; record uncaught context
failures and reject missing results. Other callers remain sequential.
Account stays serial. The cart fixture remains before cart QA and
checkout fixture creation remains after it. Add scheduler negative
and coverage tests to both corresponding mandatory cart steps, with
updated workflow digest. No changes to lock, cache or deployment.
Actual benefit and session independence require green exact-head CI;
compare all three width results and existing screenshots/audits.


## Cart measured; overlap store image downloads with Intelligence tests

Run 48128349951 at d228a58: 215 s runner-to-gate, seven required checks
passed. Cart step 19.34 s versus 24.63 s; concurrent viewports 16.46 s,
all three results successful and unchanged coupon/quantity assertions.
Checkout pair 19.60 s, six widths successful with no submission.
Commerce 206 s, including 44 s Chromium with verified APT hit; all
three browser lanes hit cache. The overall comparison remains variable.

Store runtime 153 s: fixture build and test block 38.02 s, of which
build/load ~5.54 s and remaining tests ~32.48 s. Store preparation
22.55 s included ~11.7 s of image downloads and ~10.5 s DB health wait.
Rather than replacing the tested Intelligence image or its cache,
prefetch the existing digest-pinned db, wordpress and CLI images
while the original fixture build/tests run. Only in hosted isolated
store_runtime and serial_store_runtime lanes before .env exists.
No container, database, secret or additional image version created.
Bound optional prefetch to 40 s (+5s kill grace), join both children,
preserve mandatory fixture exit status, and allow the existing
Compose startup to retry if prefetch fails. Preserve all fixture,
scheduler and runtime verification commands and their order.
Log prefetch and fixture exit codes. No new runner or persistent cache.
Measure actual overlap and contention before accepting.

## Workflow repair

The f2f1667 candidate had a corrupted workflow due to replacement-string
expansion of the shell pattern containing dollar-sign and apostrophe.
GitHub did not expose a workflow run for that SHA. Reconstructed ci.yml
from the last green d228a58, applied exactly two literal replacements,
verified the complete reverse transform reproduces the previous file,
and checked unchanged job and step inventories before updating the digest.
No test removal or gate changes. Exact-head CI remains required.

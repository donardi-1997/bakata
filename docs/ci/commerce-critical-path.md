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

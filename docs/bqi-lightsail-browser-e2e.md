# BQI Lightsail browser acceptance

Separate live acceptance from the existing local CI fixture tests. Target is
hardcoded to https://qa.bakata.store. Run from a local OpenCode workstation
with the repository's pinned Playwright dependencies (not the 2 GiB server).

- Use branch chatgpt/bqi-lightsail-browser-e2e, based on the deployed
  6f4768d candidate. This branch only adds test code and docs; no deployment.
- In qa, npm ci and npx playwright install chromium; inspect the test first.
  Chromium is installed on the local workstation, never Lightsail.
- Run `.\qa\run-lightsail-smoke.ps1` from an interactive local PowerShell
  window. It asks for the Basic Auth password with hidden input, launches
  `node qa/lightsail-smoke.mjs` from repository root with
  `BAKATA_QA_LIVE=YES_QA_ONLY` and `BAKATA_QA_HTTP_USER=qa-review`, then clears
  the environment variables. Never send the password in chat or put it in a
  shell argument, file, trace, Git or report.
- Report is in a random temporary local directory. Screenshots capture
  storefront only, not browser authentication, wp-admin or real customer data.
  Review/redact evidence before sharing. Do not upload traces/HAR or cookies.
- The script tests anonymous 401, HTTPS redirect, noindex/banner, responsive
  home/catalog/product/cart/checkout, axe and the three synthetic SKUs across
  320/375/768/1024/1440 viewports. Its strict network guard rejects
  cross-origin requests and every write except exact synthetic product/cart
  operations in that fresh session. It never submits checkout, registers
  accounts, requests password reset or pays. Offline guard regression:
  `cd qa; npm run test:cart-write-guard`.
- The currently deployed QA guard denies all REST writes. A 403 on Store API
  cart writes is a finding, not an excuse to weaken the guard; classify and
  propose only a narrow session-cart allowlist with negative tests for
  checkout/provider/admin writes. No server changes without a separate review.
- Use OpenCode/browser manual inspection to extend quantity update/removal,
  reload, keyboard navigation, console, asset failures, and checkout read-only.
  Do not bypass Basic Auth or use production. Record PASS/FAIL/BLOCKED and
  actual HTTP status, viewport, reproducible steps and sanitized evidence.
- No real orders or payment, no extra AWS spend, no merge/deploy, no changes
  to main, credentials, providers or production. Existing local CI suite
  remains unchanged. Live browser execution is pending the operator.
- Partial authenticated read-only observations are recorded in
  `docs/bqi-lightsail-browser-e2e-results.md`; they are not the Playwright
  acceptance result and include explicit pending gates.

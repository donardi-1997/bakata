# BQI Lightsail browser acceptance

Separate live acceptance from the existing local CI fixture tests. Target is
hardcoded to https://qa.bakata.store. Run from a local OpenCode workstation
with the repository's pinned Playwright dependencies (not the 2 GiB server).

- Use branch chatgpt/bqi-lightsail-browser-e2e, based on the deployed
  6f4768d candidate. This branch only adds test code and docs; no deployment.
- In qa, npm ci and npx playwright install chromium; inspect the test first.
- Set BAKATA_QA_LIVE=YES_QA_ONLY, BAKATA_QA_HTTP_USER=qa-review and supply
  BAKATA_QA_HTTP_PASSWORD through a secure local prompt or environment.
  Obtain the password privately via the QA host SSH command already provided.
- Run node lightsail-smoke.mjs. Unset the password after the run. Do not
  write secrets in files, shell arguments, traces, Git, prompts or reports.
- Report is in a random temporary local directory. Screenshots capture
  storefront only, not browser authentication, wp-admin or real customer data.
  Review/redact evidence before sharing. Do not upload traces/HAR or cookies.
- The script tests anonymous 401, responsive homepage/catalog/product/cart,
  axe results, native cart and checkout view with fresh browser contexts.
  It rejects cross-origin requests and non-cart write requests. It never
  submits checkout, registers accounts, requests password reset or pays.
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

# RC2 / BQI recovery consolidation — 2026-12-05

**Merged as code only via PR #166** at `f74608fb621e8c32e558737b72931b4bd387b79a`
(2026-12-05 20:09 UTC); operational and commercial status remains **NO-GO**.
The recovery candidate was constructed against main
`088ec56144da760d0dd875a10fcfd4b1eefe02f8`, then synchronized and validated on
its final head. This is not a deployment or acceptance. It does not relax QA
Guard, security or commercial approval gates. No legacy Dev CD, old Foundation
CI, third-party MariaDB, derived root WP-CLI build or original RC2/Dev
operational configuration is restored.

## Exact source refs
- #137: `5ee01aa8ae49821a4c81456e468901cafa52d7e8` — [archive/pr-137-5ee01aa](https://github.com/donardi-1997/bakata/tree/archive/pr-137-5ee01aa)
- #138: `1e46ca572641993b69cf5b96567da286f27f5f2e` — [archive/pr-138-1e46ca5](https://github.com/donardi-1997/bakata/tree/archive/pr-138-1e46ca5)
- #148: `421b7f597859ca86f99843f3a8731fb33d3a7559` — [archive/pr-148-421b7f5](https://github.com/donardi-1997/bakata/tree/archive/pr-148-421b7f5)
- #150: `425b34ec7c46536f956938d066f01b1014fbafe2` — [archive/pr-150-425b34e](https://github.com/donardi-1997/bakata/tree/archive/pr-150-425b34e)
- #151: `e45799b9778089f8ec4ac6b8c530167079e160e6` — [archive/pr-151-e45799b](https://github.com/donardi-1997/bakata/tree/archive/pr-151-e45799b)
- #152: `af0ce27e32f9f0953f571dfaf5f9329717889961` — [archive/pr-152-af0ce27](https://github.com/donardi-1997/bakata/tree/archive/pr-152-af0ce27)
- #155: `937a21378fef9d8c722aa0141b9ec0b56ca73486` — [archive/pr-155-937a213](https://github.com/donardi-1997/bakata/tree/archive/pr-155-937a213)
- #156: `8e1451baef89ef57f3684b802110f6179dc58176` — [archive/pr-156-8e1451b](https://github.com/donardi-1997/bakata/tree/archive/pr-156-8e1451b)

## Recovered content
RC2 checkout/legal draft/payment preview and synthetic tests; Lightsail isolated topology, browser/admin guard harness and results; catalog/recovery fixtures and attestation; Mercado Pago evidence, preference recovery, sandbox-specific guard, cron and metadata-egress candidate. BAO #155 checkout accessibility fix and regression moved into the checkout domain. #137's reusable post-restart WordPress health check is retained; its Dev-specific SNS/IAM/service activation is archival only. Reusable alert contract: exact environment-bound topic and role, default-deny, minimal message, receipt required, mocked negative tests; design QA/production recipients and IAM separately before enabling.

## Source-selection manifest
Exact blob copies unless explicitly noted:
- `docs/bqi-lightsail-browser-e2e-results.md` — #151, blob `ed492a30f1cf2a10c9218b01dc7e884b969dd050`
- `docs/bqi-lightsail-browser-e2e.md` — #151, blob `7dc8356639b5a0e86b3f958f5a4bdb3424c59916`
- `docs/bqi-lightsail.md` — #156, blob `294947ba5db56c94b49db37f5195c2263dcd5669`
- `docs/bqi-qa-recovery-catalog-payment.md` — #152, blob `1245da177d90cdcc89d48776b45bf46b14133997`
- `docs/checkout-colombia.md` — #150, blob `76f2bc6c236f29cb0fa734678595f99ac1e61cdd`
- `docs/evidence/mercado-pago-qa-2026-12-04/installer-denied.png` — #156, blob `59ee600c96df265d472224ec17249caa09e5a432`
- `docs/evidence/mercado-pago-qa-2026-12-04/payment-settings.png` — #156, blob `c954e42b1e8844c29affa6f58cb8ed91a094fbae`
- `docs/evidence/mercado-pago-qa-2026-12-04/plugins.png` — #156, blob `f9988ec01f5ef04c0aa282f11fdeb0fc4b30f2ca`
- `docs/legal-drafts-colombia.md` — #150, blob `bdb8a1feee7adb89abd918ee3967252012521f88`
- `docs/mercado-pago-qa-acceptance-2026-12-04.md` — #156, blob `81d8edb0d90ead5f3f77710ec5ccd3485aa9ac9c`
- `docs/payments-colombia.md` — #150, blob `d5e95203f1904c338f166b3ec0a898527c8e393f`
- `infra/bqi-lightsail/catalog/extended.json` — #152, blob `8134bfc8f15cbec00a6927d8b740ad3ce28780d8`
- `infra/bqi-lightsail/compose.yaml` — #156, blob `302c1c98b74a5baf4b408c454a2ac43715700df1`
- `infra/bqi-lightsail/mu-plugins/00-qa-cart-remove-batch.php` — #156, blob `7bfb1554e33befd2178f43c4a0331c68eff10dbb`
- `infra/bqi-lightsail/mu-plugins/mp-preference-recovery.php` — #156, blob `7215badae95e8f4063aab118cd70e540de23151b`
- `infra/bqi-lightsail/mu-plugins/qa-guard.php` — #156, blob `51e6a6bdffeaf6846a67aaad5127a9d48eac1d4b`
- `infra/bqi-lightsail/nginx-upstream.conf` — #150, blob `c42a7572505fd5f90b426e3b0a787f826d8741ba`
- `infra/bqi-lightsail/runtime-manifest.json` — #156, blob `f22204a9f6fcac85d9813b74e6622342b5d037a4`
- `infra/systemd/bakata-lightsail-qa-wp-cron.service` — #156, blob `9583ea128aeab47bde5c015c5ee83fa580e56358`
- `infra/systemd/bakata-lightsail-qa-wp-cron.timer` — #156, blob `9d32b7257dbcde16fd907da7698feb0eab092f50`
- `infra/systemd/bakata-qa-metadata-egress-guard.service` — #156, blob `87bbb66bb874a1af92421bb42f92fa38fa769266`
- `qa/bqa08-admin-inspect.mjs` — #151, blob `3c3add411751d63ffd40307082d944ddf7b4dc9f`
- `qa/bqa08-auth-nojs.test.mjs` — #151, blob `db48e1c3d9cea0cc778b6ceaa876d4f6484bd3bc`
- `qa/bqa08-block-report.mjs` — #151, blob `1680b1612f8e65f7fde2dde18a574da6862cedfc`
- `qa/bqa08-browser-network.mjs` — #151, blob `93adb513b46b8e535cfab0a4304485f688b86815`
- `qa/bqa08-final-document.mjs` — #151, blob `0a12e18f9477ff1cc589b129ce75f1f9487181c5`
- `qa/bqa08-halt.test.mjs` — #151, blob `0827f948421a3aaa971cf8f8cd4cb73e87aa0490`
- `qa/bqa08-outcome.mjs` — #151, blob `ef76fbbb8f9349ed4c5b51501b0d14379986d1c2`
- `qa/bqa08-outcome.test.mjs` — #151, blob `c5e02ce4edd241cbeb6596629ffc849a85da90b2`
- `qa/bqa08-profile-cleanup-test-driver.ps1` — #151, blob `7ad8477f77ca10cedbd28a030215d8b58db604d4`
- `qa/bqa08-profile-cleanup.ps1` — #151, blob `39905f5bd4ac980550079407c54c69cbe4e96919`
- `qa/bqa08-profile-cleanup.test.ps1` — #151, blob `8b073313d1feabfe2b92776af20aaa73044c081a`
- `qa/bqa08-profile-crash-fixture.mjs` — #151, blob `b4ce86a2ebe0b6deee4a672136ea42ba00244de8`
- `qa/bqa08-profile-crash.test.ps1` — #151, blob `6b5cff406728ff2831c5057f1513c4c725f4c6b8`
- `qa/bqa08-profile-fixture.mjs` — #151, blob `9f83fc1d2d134673903c1506f2a96e52b67bd55f`
- `qa/bqa08-readonly-guard.mjs` — #151, blob `b8918ff1779768eef83f46c3248189ce6d63ffaa`
- `qa/bqa08-readonly-guard.test.mjs` — #151, blob `623a496d65cf8ecdc1219827c35e17f22acfe026`
- `qa/bqa08-runner-fixture-loader.mjs` — #151, blob `3b2a7c89ba6f97dae9a1415107238e87182c14e0`
- `qa/bqa08-runner.integration.test.mjs` — #151, blob `914bb3a2a16d842904b9abd2cee3a4a992b1e04c`
- `qa/bqa08-session.mjs` — #151, blob `646efe28beef9d2c0fe02517869cc5844ea72572`
- `qa/bqa08-session.test.mjs` — #151, blob `852f65f9049a3ff87d6a627b700dd5db54055461`
- `qa/bqa08-transport.mjs` — #151, blob `8de93873e630357a73266c069d3954dc2e1f9b3c`
- `qa/bqa08-transport.test.mjs` — #151, blob `d9963de7516711a7314d044f1e625e74d7d194e3`
- `qa/bqa08-webrtc.test.mjs` — #151, blob `79d6ddf3ef13f19cf55b1c88091cc725b668a000`
- `qa/cart-write-guard.mjs` — #151, blob `2d05e97cbaffc95dbcaaaab8630a851e39274818`
- `qa/cart-write-guard.test.mjs` — #151, blob `d84ea2a6a098d953a0b79064bbb4d39090c568e8`
- `qa/checkout-accessibility.mjs` — #155, blob `2a5c8789c9f491472a9ed4c668c83ea859dc0b6a`
- `qa/checkout.mjs` — #150, blob `5226624ca979619506bf8c2db7b4c3b0c3843709`
- `qa/lightsail-smoke.mjs` — #151, blob `f9c0236a49f79215b2af87dcaaa91cf60d5f314b`
- `qa/package.json` — #151, blob `05ae3a4fc80b2c6ba7b62210956fcd4af87d8e94`
- `qa/run-bqa08-admin-inspect.ps1` — #151, blob `892452847220c384be524919cf7e472210c7e5f0`
- `qa/run-lightsail-smoke.ps1` — #151, blob `0cde9d326649d003628084c6659a710e163a8576`
- `qa/synthetic-product-link.mjs` — #151, blob `e535b12e90d804745b79a5a6902d9f3fa42d1065`
- `qa/synthetic-product-link.test.mjs` — #151, blob `a591d6cc766db1834f1dc4e5f8690bcf9ac25cbb`
- `scripts/bqi-lightsail-artifact-test.py` — #150, blob `8af9fea08fa81fbbd8b64b363340c156e31a255a`
- `scripts/bqi-lightsail-artifact.py` — #156, blob `1f52ad2b2f97f1b25cc5c50a761630fbdf31d1fd`
- `scripts/bqi-lightsail-baseline-seed-ci.php` — #152, blob `c25b5b9b467ac5f65b0448cc845e89c2f3feaf13`
- `scripts/bqi-lightsail-bootstrap.sh` — #156, blob `e1c33933cbb1ac2fb98273f3fb24a43340e7bdea`
- `scripts/bqi-lightsail-cart-guard-test.php` — #156, blob `41b8890ee620505495771afc1d0cc2b614fc7a03`
- `scripts/bqi-lightsail-catalog-drift-ci.php` — #152, blob `825ad1843297fa95c524b4edeb1f99d73ab45aa5`
- `scripts/bqi-lightsail-catalog-import-ci.php` — #152, blob `bfa3d12a29ad4eb1f728714a393ef909d4bd4a59`
- `scripts/bqi-lightsail-catalog-plan.py` — #152, blob `c6b25f21caeccd425d12abb9a068c094c951059d`
- `scripts/bqi-lightsail-compose-test.py` — #156, blob `782820ad4c4388c3065e512a14806ca66993ab84`
- `scripts/bqi-lightsail-compose.sh` — #156, blob `26b387b6ebd5f869f2f65f756725356ee8cdcb10`
- `scripts/bqi-lightsail-cron-test.py` — #156, blob `b84fd36a574dd699e2d9c606c195aa36077dec20`
- `scripts/bqi-lightsail-metadata-egress-guard-test.py` — #156, blob `cee44e598d10da727284cefcfc52a1741eb8e5c0`
- `scripts/bqi-lightsail-metadata-egress-guard.sh` — #156, blob `7788dd0764a75c5dec3715f9d93821c4ead49526`
- `scripts/bqi-lightsail-mp-artifact-test.py` — #156, blob `287c7dfa56634df6144d2cf8664121be96d814e8`
- `scripts/bqi-lightsail-mp-artifact.py` — #156, blob `3ec16d661a10b85c6a5b62cb8461e522f6286bbe`
- `scripts/bqi-lightsail-qa-import-preflight-test.py` — #152, blob `041302bf42540d29ff4295f57fbffbc1ed1a08b0`
- `scripts/bqi-lightsail-qa-import-preflight.py` — #152, blob `027fa41e2445547a5d0283cccef9851d51791c5c`
- `scripts/bqi-lightsail-recovery-attestation-test.mjs` — #152, blob `4c1caa36dd7bdd02d2ace2c61db6c4ed493bc304`
- `scripts/bqi-lightsail-recovery-attestation.mjs` — #152, blob `b7d1645730539f063624f02ef0cc48382414beee`
- `scripts/bqi-lightsail-recovery-catalog-test.py` — #152, blob `47477f7b575b265e328ddf13e0f34a6106ac96ac`
- `scripts/bqi-lightsail-recovery-verify.py` — #152, blob `c98f1e9700f53eae30d53e86cc8ceee4ba60b3c1`
- `scripts/bqi-lightsail-test.py` — #156, blob `7a44f93c4c0778ceae392c4a7b1981217775c008`
- `scripts/bqi-lightsail-validate.py` — #156, blob `9bf7465660f8ed66f6fa1fbbeda4cf0fe560b150`
- `scripts/bqi-lightsail-wp-cron.sh` — #156, blob `3627d236ca60bb33d82c4acb21925ad747b10e68`
- `scripts/checkout-fixtures-ci.php` — #150, blob `4c71f7d5bd6c4072058591694e5d39cc177af237`
- `scripts/consistent-compose-snapshot.sh` — #137, blob `435c03af9a1a8f68325480d1cd3120cb60cd0155`
- `scripts/test-mp-preference-recovery.php` — #156, blob `33b16dc585374a98ca5c2d98910ec848e938ef1c`
- `scripts/test-payment-preview.php` — #150, blob `2e14eccba18f7b88aaca0d388f4325c304762fc8`
- `wp-content/plugins/bakata-core/src/Payments/PaymentPreview.php` — #150, blob `4da8740a227f54c592599b0c940c31ea9da4eca6`
- `wp-content/plugins/bakata-core/src/Payments/PreferenceRecovery.php` — #156, blob `d1511ae47b68ec2fd319a32cc87d55c73e9ccc7d`
- `wp-content/themes/bakata/assets/css/checkout.css` — #150, blob `617bf7edbeeec294972d35fd058ee057396147d3`
- `wp-content/themes/bakata/assets/js/checkout-accessibility.js` — #155, blob `34ae517f43d970da4f4ed3f28911ae3569906c8e`
- `wp-content/themes/bakata/inc/store-checkout.php` — #150, blob `5e468d5fd346ce1d0571dc71562948e6d495264a`
- `.github/workflows/bqi-lightsail-validation.yml` — composed from #151 browser/Windows steps and #156 QA/MP steps, narrowed to PRs against main.
- `.github/workflows/bqi-qa-recovery-catalog-offline.yml` — #152 offline and disposable suites retained, trigger retargeted to main only.

## Unresolved variants (must reconcile before acceptance)
- `.github/workflows/bqi-lightsail-validation.yml` — combined candidate; verify all coverage; #151: `6a6fdb9d4bdb17a65f9e83d8a81703d8b291b342`, #156: `f3554f13a0fd4842b8d3fe3af96448e4d18bc278`.
- `infra/bqi-lightsail/mu-plugins/qa-guard.php` — #156 is the provisional later sandbox candidate, not proven a superset; independently reconcile; #151: `1d53dec4620a5d7267d8982027d75e88ab7aafc1`, #156: `51e6a6bdffeaf6846a67aaad5127a9d48eac1d4b`.
- `scripts/bqi-lightsail-cart-guard-test.php` — #156 is the provisional later sandbox candidate, not proven a superset; independently reconcile; #151: `243d8b79da0845f0924f6767a0fe5275a15834d6`, #156: `41b8890ee620505495771afc1d0cc2b614fc7a03`.
- `scripts/bqi-lightsail-mp-artifact-test.py` — #156 is the provisional later sandbox candidate, not proven a superset; independently reconcile; #152: `8f3f705e8420b6f4236c916cbbeafc3ea5744549`, #156: `287c7dfa56634df6144d2cf8664121be96d814e8`.
- `scripts/bqi-lightsail-mp-artifact.py` — #156 is the provisional later sandbox candidate, not proven a superset; independently reconcile; #152: `1e620ed627e9a396ded79e4d99c220ea991573fc`, #156: `3ec16d661a10b85c6a5b62cb8461e522f6286bbe`.
The #151 guard and #152 artifact variants remain fully accessible in archived refs. In particular do not assume passing tests of a provisional variant prove preservation of earlier negative controls. No change to current QA runtime is authorized. Checkout authenticated, callback/relay, failed/pending/cancelled checkout, restore, commercial/legal, and active-service rollback remain blocked or unverified. Historical test results are bound to their source heads and artifacts, not this combined candidate. The source evidence screenshots are existing tracked blobs; do not export or publish them. The #155 accessibility regression overlaps the BTH #146 harness, now integrated; #146 extracted the shared assertions to `qa/bth/checkout-accessibility-case.mjs` and the standalone `qa/checkout-accessibility.mjs` still invokes them. The prior test logic was refactored, not dropped.

## Main retained / intentionally deferred
- `.github/workflows/bqi-qa-validation.yml` — main retained; source archive available for independent review
- `.github/workflows/ci.yml` — main retained; source archive available for independent review
- `.github/workflows/dropify-catalog-validation.yml` — main retained; source archive available for independent review
- `.github/workflows/qa-backup.yml` — already identical in main
- `.github/workflows/qa-deploy.yml` — already identical in main
- `.github/workflows/qa-destroy.yml` — already identical in main
- `.github/workflows/qa-provision.yml` — already identical in main
- `.github/workflows/qa-start.yml` — already identical in main
- `.github/workflows/qa-stop.yml` — already identical in main
- `.github/workflows/research-aws-validation.yml` — main retained; source archive available for independent review
- `.github/workflows/research-credential-delivery.yml` — main retained; source archive available for independent review
- `.github/workflows/research-credential-validation.yml` — main retained; source archive available for independent review
- `.github/workflows/research-dashboard-browser.yml` — main retained; source archive available for independent review
- `.github/workflows/research-history-scale.yml` — main retained; source archive available for independent review
- `.github/workflows/research-image-publish.yml` — main retained; source archive available for independent review
- `.github/workflows/research-local-lab.yml` — main retained; source archive available for independent review
- `.github/workflows/research-pilot-readiness.yml` — main retained; source archive available for independent review
- `.github/workflows/research-receipts-validation.yml` — main retained; source archive available for independent review
- `.github/workflows/research-retention-scale.yml` — main retained; source archive available for independent review
- `compose.yaml` — main retained; source archive available for independent review
- `docs/aws-cd-activation.md` — main retained; source archive available for independent review
- `docs/bqi-approval-evidence.md` — main retained; source archive available for independent review
- `docs/bqi-qa-infrastructure.md` — main retained; source archive available for independent review
- `docs/mvp-rc-checklist.md` — main retained; source archive available for independent review
- `docs/release/rc2-bqi-consolidation.json` — main retained; source archive available for independent review
- `docs/release/rc2-bqi-consolidation.md` — main retained; source archive available for independent review
- `infra/Dockerfile.wp-cli` — main retained; source archive available for independent review
- `infra/bqi/.env.example` — already identical in main
- `infra/bqi/Dockerfile.wp-cli` — already identical in main
- `infra/bqi/bqi-qa-compose.service` — already identical in main
- `infra/bqi/compose.yaml` — already identical in main
- `infra/bqi/github-oidc-trust.json` — already identical in main
- `infra/bqi/mu-plugins/bqi-qa-banner.php` — already identical in main
- `infra/bqi/nginx-qa-http.conf` — already identical in main
- `infra/bqi/nginx-qa-https.conf` — already identical in main
- `infra/bqi/nginx-qa-limits.conf` — already identical in main
- `infra/bqi/qa-stack.json` — main retained; source archive available for independent review
- `infra/bqi/ubuntu-snapshot.sources` — already identical in main
- `infra/bqi/workflow-iam-policy-matrix.md` — main retained; source archive available for independent review
- `infra/research-worker/Dockerfile` — main retained; source archive available for independent review
- `infra/research-worker/run-fixture.sh` — main retained; source archive available for independent review
- `scripts/bootstrap.sh` — main retained; source archive available for independent review
- `scripts/bqi-bootstrap-host.sh` — already identical in main
- `scripts/bqi-check-dns.py` — already identical in main
- `scripts/bqi-qa-backup.sh` — already identical in main
- `scripts/bqi-qa-deploy.sh` — already identical in main
- `scripts/bqi-qa-ops-lib.sh` — already identical in main
- `scripts/bqi-qa-safe-stop.sh` — already identical in main
- `scripts/compose-receipt-race.yaml` — main retained; source archive available for independent review
- `scripts/run-research-catalog-mtls.py` — main retained; source archive available for independent review
- `scripts/test-bqi-contracts.py` — main retained; source archive available for independent review
- `scripts/test-dropify-research-worker.sh` — main retained; source archive available for independent review
- `scripts/test-dropify-wordpress-sandbox.sh` — main retained; source archive available for independent review
- #156's old Foundation workflow is not restored; recovered tests run through current BQI workflows and the required Foundation check.
- #137 legacy Dev unit, IAM example, notifier, mock tests, old workflow and doc changes remain in its archive; no SNS role, topic or subscription change.
- #148 retired CD is historical only.

## Post-merge verification and remaining gates

- Final PR head `3aeb1860722e9b1877aef1a6e4a8e04caec778d9`: required `checks`
  passed; BQI offline infrastructure, Lightsail, browser, recovery/catalog and
  disposable-runtime validations passed. Serial-control jobs were skipped
  because this was not a `bci control` run.
- Post-merge `main` at `f74608fb621e8c32e558737b72931b4bd387b79a`: Foundation
  run `47563689640` and BQI offline infrastructure run `47563689663` passed.
- The exact QA Guard manifest mismatch on earlier head `a025bf8` was corrected
  in `3aeb186`; see the candidate-integrity note below. This validates bytes in
  the offline candidate, not the active QA runtime.
- Exact variant review, callback/relay and concurrent recovery acceptance,
  operational backup/rollback approval, and any live QA promotion remain
  separate gates. The merge authorized none of them.
- PR #170 later added offline staging of the consolidated overlay from the
  exact code commit. It validates source/rollback pins in scratch; it is not a
  live installer, active-service rollback proof or QA authorization.

Do not infer live acceptance from the merged files or CI results.

## 2026-12-05 — Mercado Pago artifact variant reconciliation
The two artifact verifier/test paths above use the stricter #152 implementation rather than the provisional #156 pair, retaining #156's 64 KiB entrypoint cap and foreign-root rejection test. The fixed ZIP SHA and version are unchanged. This restores bounded compressed/expanded size and entry count, casefold duplicate detection, ambiguous path and regular-file checks, encrypted member rejection, file-as-directory detection, CRC, author and WC tested-version metadata, and explicit INTEGRITY_ONLY / installation_authorized=false receipts. Added negative fixtures for foreign root, ambiguous name, colon, oversized entrypoint and duplicate identity. CLI still accepts only one ZIP path; both offline workflows invoke the CLI/test script, not the old Python return type. The exact final head's BQI/Foundation CI passed in PR #166. No installation, payment approval, QA runtime change, or relaxation of remaining guard/workflow gates.


## QA Guard reconciliation (2026-12-05)
Retain #156 sandbox approval and provider/checkout gates without expansion. Recovered #151's exact one-key remove payload and JSON-array requirement (associative decoding alone cannot distinguish a numeric-key object). Added negative fixtures for extra/non-string/empty key, object-shaped requests, ambiguous raw locale, duplicate/invalid nonce headers, and lazy session/cart hydration (including pre/post nonce checks, foreign key, wrong product, missing session, load/hydrate exceptions, and invalid nonce before initialization). These fixtures passed on the final PR #166 head; remaining workflow coverage and live operational approval stay separate. No real payment, checkout or cloud execution was authorized here.


## Candidate integrity manifest refresh

## Mercado Pago sandbox policy follow-up

The isolated branch `qa/mp-policy-hardening-2026-12-05` started from PR #166
head `894e91ad3e3190a7f395e38770a1edd75e3af152`; #166 merged at
`f74608fb621e8c32e558737b72931b4bd387b79a`. It incorporates current
`origin/main` `57310a34ad6a159584b066abe3c8c732da0cdd2f`, including #170's
non-executing candidate preparation and #171's strict offline payment-query
parser/recovery gate, plus the strict batch-shape/hydration tests and integrity
contract. It hardens the #156 QA Guard rather than re-copying it, narrows
sandbox egress, requires a versioned policy/mode/test-token selection, and
records the remaining callback/relay block. #171 does not add a runtime
endpoint or prove forwarding. This follow-up is not a runtime deployment or
payment authorization. OC-1 owns review and any eventual merge.

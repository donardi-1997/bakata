# Mercado Pago integration correlation — diagnosis checkpoint, 2026-12-10

**Status: paused (WIP).** No deployment to PROD. Checkout Pro stays inactive.
The local MP sandbox remains the regression tool.

## Write points in the official plugin 8.11.0

| Option | Writer | Path |
|---|---|---|
| `_mp_integration_code_verifier` | `Store::setCodeChallengeAndVerifier()` | `src/Configs/Store.php:441-449` |
| `_mp_integration_code_challenge` | `Store::setCodeChallengeAndVerifier()` and `Store::setCodeChallenge('')` | `src/Configs/Store.php:441-449`, `src/Admin/Settings.php:495` |
| `_mp_integration_id` | `Settings::mercadopagoIntegrationLogin()` after the onboarding POST | `src/Admin/Settings.php:694-697` |

`setCodeChallengeAndVerifier()` is called only from
`Seller::getIntegrationLoginUrl()` (`src/Configs/Seller.php:976-996`), which is
called only by the `mp_integration_login` AJAX handler. On the browser side,
`mpRedirectSellerToIntegrationAuthLogin()` posts that AJAX; it is invoked by the
`#mp-integration-auth-login` / `#mp-integration-auth-login-update` click handler
and by the country Continue handler when the button carries
`data-switch-account`.

## Race

The verifier/challenge are written **before** the onboarding POST; the
integration id is written **after** its response. WordPress has no transaction
across those writes. Two concurrent AJAX invocations (two tabs, an operator
click plus an agent action, or a retry) can interleave:

1. A writes verifier A + challenge A.
2. B writes verifier B + challenge B.
3. A's response writes integration id A.
4. B's response writes integration id B.

The final id and verifier belong to different attempts. Observed mismatches:

- onboarding `cdafdd6c` vs stored `014fc9d9`
- onboarding `c82646d2` vs stored `fc9108ed`
- onboarding `b46945ba` vs stored `a755fe76`

The callback then sends an id with another attempt's verifier and Mercado Pago
returns `CPP_CA_0000026` (`error in decrypt credentials or invalid
cryptography`).

## Plugin defect or Bakatá interference?

Bakatá Core does not write these three options. Its MP code reads them,
enforces test mode and the egress allowlist, and reconciles canonical payment
state. The defect is in the official plugin's multi-request option protocol;
concurrent actors in Bakatá (multiple admin tabs/agents) make it observable.
A second concurrent AJAX call is sufficient; no Bakatá code is required.

## PKCE observation

`Store::setCodeChallengeAndVerifier()` computes
`base64(hex(sha256(verifier)))` (88 chars) instead of standard PKCE S256
`base64url(raw sha256)` (43 chars). PROD readback confirmed the stored pair
matches the plugin formula and not standard PKCE. This was **not** changed:
no cryptographic or OAuth mechanism is altered by the Bakatá guard.

## `_test_user_v1` and the configuration backup

The backup `mp-config-backup-20261210GMT1746080.json` contains 28 existing MP
options and does not contain `_test_user_v1`. That option was absent at backup
time, consistent with the server-side seller lookup having been blocked by
`WP_HTTP_BLOCK_EXTERNAL=true` (it is written only from `/users/me` tags). The
restore procedure reports `missing_required:["_test_user_v1"]` as information,
not failure, and deletes `_test_user_v1` if a later linking attempt creates it,
so the original state is restored exactly (`different_now=0`, `extra_now=0`).

## Guard (WIP)

`wp-content/plugins/bakata-core/src/Payments/MercadoPagoIntegrationCorrelation.php`
implements a lock plus an operation ledger keyed by integration id, storing
only SHA-256 hashes. It accepts or rejects the values produced by the official
plugin; it never generates, replaces or weakens a verifier, challenge, OAuth
exchange or identity check.

Pending before a PR: runtime hook adapter, concurrency/expiration/idempotency/
reload/recovery/rollback tests, sandbox reproduction, Full CI, and technical
review by A1/A3.

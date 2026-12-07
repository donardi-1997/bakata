# Bakatá Control — Managed Login v2

The existing user pool is Essentials, uses one browser client, administrator-only account creation and mandatory TOTP MFA. Managed Login v2 changes branding and localization, not user credentials or MFA enrollment. The domain-level switch applies to every client; confirm that only the intended client exists before deployment.

`EnableManagedLogin` defaults to false (classic). Opting in changes the existing Cognito domain branding version to 2, creates a client-bound managed login style using the Bakatá green palette, neutral background and centered rounded form, and enables the fixed Spanish language hint on the OAuth authorize request. Existing OAuth callback/logout origins, scopes, PKCE, JWT authorizer and user pool are unchanged. Cognito owns the exact MFA field layout and text. No custom password/MFA form or interception is introduced.

## Activation

Require CI for the exact commit, verified release package publication, and a reviewed change set preserving all existing parameters (including the ACM ARN). Set EnableManagedLogin=true. Reject replacement of the user pool, client, domain or API; only the branding style, domain in-place update and expected portal updates are acceptable. AWS ValidateTemplate is structural only; it does not establish that the service accepts all branding settings. Cognito requires live validation and may take time to propagate.

Test a fresh sign-in in a private window, existing authenticator TOTP, Spanish rendering, invalid-code handling, redirect to both configured origins, logout and private API denial. Do not send or log a TOTP code. If the managed branding fails, revert EnableManagedLogin=false through a reviewed change set, preserve the prior package version if necessary, and verify classic login. No account reset, new credentials, MFA disabling, user pool replacement or domain change. Custom logo asset and actual rendered visual acceptance remain optional follow-ups.

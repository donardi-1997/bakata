# BCO-07 — private serverless portal candidate

No third Lightsail instance. Initial architecture: HTTP API with three public
login-shell routes and one JWT-authorized GET /api/overview route; two
separate Lambda roles. Shell cannot read inventory. Data role allows only
three Lightsail Get APIs in us-east-1 and its own log writes. No SSM, deployment
permissions, AWS keys, GitHub tokens, payment/provider access, or database
connection. Cognito admin-created users only, required software-token MFA,
explicit bakata-control-readers group, OAuth authorization code + PKCE,
15-minute access token. API checks scope; Lambda also checks token_use,
issuer, client_id, group and subject. Tokens stay in browser memory; session
storage only holds short-lived PKCE verifier/state. No external JS.

The publicly reachable shell exposes only static login UI and public OAuth
configuration. Data requires authentication and group authorization. Not a
network-private endpoint. API returns sanitized regional inventory and
available snapshot counts, not logs, actual checkout, deployment receipts
or health. This is the first hosted read-only subset of the local dashboard.

## Provisioning prerequisites (not performed)
- Owner-approved cloud budget and region us-east-1; review current prices.
- Versioned, private release-package bucket and exact S3 object version.
  Package with scripts/package_bakata_control_portal.py; record SHA-256.
- Review CloudFormation template, validate via AWS and create a change set;
  no automatic provisioning workflow. Stack name short enough for function
  names; unique Cognito domain prefix. Review account quotas/concurrency.
- Create only authorized user accounts and group membership with MFA
  enrollment. No public self-registration; never publish invitation details.
- Verify unauthenticated data API rejection, wrong group/ID token rejection,
  successful access-token flow and sanitized two-environment overview on
  the default API HTTPS endpoint. Confirm actual Cognito claim serialization.
- Custom domain control.bakata.store: external authoritative DNS ownership,
  ACM certificate and API Gateway domain mapping required. Update exact
  callback/logout URLs and origin together in a reviewed follow-up change.
  No DNS record is modified by this candidate. AWS inventory did not show a
  Bakatá hosted zone, Cognito user pool, HTTP API or ACM certificate.
- Browser/mobile acceptance and real AWS integration remain pending; tests
  are offline only and no stack or cloud resources are created here.

The local dashboard remains the full read-only operations view. A later
publisher will provide authenticated sanitized host observations and release
history to the hosted portal without expanding the portal role to arbitrary
SSM commands. Existing production/QA and release gates are unchanged.

## Evidencia de revisión

AWS CloudFormation ValidateTemplate aceptó la plantilla inicial (0300f0e8):
cuatro parámetros, CAPABILITY_IAM. Es validación de estructura, no creación
ni aceptación de runtime. #226 quedó fusionado en a93a93d3; la rama del portal
incorpora los seis archivos independientes de esa etapa, sin conflictos.
La pantalla borra inventario y token al vencer la sesión (también al volver
a una pestaña suspendida); no guarda refresh token. La prueba real de login,
MFA, cierre y caducidad sigue pendiente.

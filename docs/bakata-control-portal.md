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

## BCO-08a — preparación de aceptación y paquete

La rama de aceptación incorpora Playwright con interceptación total de red:
OAuth y API simulados, PKCE S256, rechazo de state incorrecto, inventario
accesible solo tras callback, contenido escapado, 390px sin desbordamiento,
recuperación de 503, rechazo de ambientes duplicados, 403, expiración y logout.
No usa credenciales reales ni llama Cognito o AWS. La UI borra datos previos
cuando falla la actualización y permite reintentar; rechaza respuestas tardías
tras expirar el token. Capturas sintéticas disponibles como artefactos CI.

El workflow del portal publica en push a main un paquete determinista con
portal.zip, template.json, source-commit y SHA256SUMS, ligado al SHA/run/attempt.
La publicación es un artefacto GitHub, no subida a S3 ni autorización cloud.
Para la preparación real aún se requiere presupuesto específico, bucket
versionado, change set revisado, usuario aprobado y prueba real Cognito/MFA.

### Preflight de cuota y publicación

Consulta AWS de solo lectura: cuota Lambda regional 10, concurrencia sin
reserva 10, ningún stack Control y ningún bucket Bakatá identificado por
nombre como release/control/artifact. La plantilla elimina las reservas de
concurrencia incompatibles con esa cuota; AWS exige conservar 100 unidades
sin reservar (https://docs.aws.amazon.com/lambda/latest/dg/configuration-concurrency.html).
Se conservan throttling API (2 solicitudes/s, burst 4), timeout y memoria
acotados. No se garantiza aislamiento de capacidad: el portal comparte cuota
con otros Lambda y requiere una prueba de carga pequeña antes de activar.
El paquete de main se publica solo después de los jobs offline y browser;
Foundation del mismo SHA se verifica por separado antes de aprovisionar.
No se pide aumento de cuota ni se crean recursos en este PR.

La primera prueba browser falló esperando el retorno OAuth simulado; se
sustituyen las redirecciones HTTP interceptadas por navegación explícita
desde un documento fixture y se añaden contadores de diagnóstico y captura
de fallo. No se modifican los gates reales de autenticación. Se exige
confirmación del nuevo head antes de fusionar.

## Frescura BAB/portal: tres relojes y refresco del agregado

El portal separa tres relojes que no deben confundirse (`app.js`):

1. **Consulta del portal**: hora de la última carga exitosa de
   `/api/overview` en este cliente. Se muestra como «Consulta del portal»
   junto a la captura del inventario; se actualiza en cada `refresh()`
   exitoso (poll de 60 s con la pestaña visible) y se limpia al cerrar la
   sesión o fallar la carga. Que este reloj avance no prueba que el
   colector haya capturado datos nuevos.
2. **Captura del colector**: `captured` de cada sección del payload
   (P0/P1/P2, inventario y BAB). Cada sobre se juzga con su propio umbral
   ya existente: P0/P2 5 min, P1 1 h y BAB 900 s del consumidor
   (`bab_aggregate.MAX_AGE_SECONDS`, sin cambios en PR5). Un agregado BAB
   con más de 900 s (hasta 24 h) se clasifica `stale` («Vencido»); con más
   de 24 h pasa a `unknown` («No disponible»).
3. **Respaldo**: antigüedad de la última copia completa
   (`latest_complete`) contra el umbral de 24 h, con compuerta de frescura
   P1 (1 h). Si la captura P1 está vencida, la sección de respaldos muestra
   «captura del colector vencida» aunque la copia tenga menos de 24 h; si
   P1 está fresca y la copia tiene 16 h, se muestra su antigüedad
   («16 h …», `Reciente`/`Inventario completo`) sin alarma de vencido. Solo
   una copia de más de 24 h se marca «Vencido» por antigüedad propia.

Refresco del agregado BAB: `scripts/bab_aggregate_refresh.ps1` toma un
mutex de instancia única (una corrida solapada sale con código 75 sin
publicar), invoca el publicador existente
(`python scripts\publish_bab_aggregate.py --publish --profile bakata`)
resolviendo la raíz del repo desde su propia ruta y sin credenciales
nuevas (usa el perfil AWS ya configurado), y deja una línea JSON saneada
por corrida (timestamp, exit, `state`/`published_version` si parsean) en
`%LOCALAPPDATA%\Temp\opencode\bab-aggregate-refresh.log`. Las guardas
CAS/monotónicas del publicador y el TTL de 900 s quedan intactos. El
operador registra la tarea con el `schtasks` exacto del encabezado del
script (cada 10 min, `/IT` interactivo sin contraseña almacenada); este PR
no registra tareas ni publica a S3. `-DryRun` valida en local sin AWS.

Fallback manual: si solo hay sesión interactiva (sin tarea registrada),
republicar con el mismo script en cada checkpoint A2. Entre tanto el
portal muestra el vencimiento real (BAB > 900 s, captura P1 > 1 h): una
captura vencida nunca se presenta como fresca.

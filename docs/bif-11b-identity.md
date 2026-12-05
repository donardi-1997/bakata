# BIF-11B.1 — Frontera de identidad WordPress (CI, sin autorización real)

BIF-11A pasó cinco workflows en a23141d. BIF-11B.1 agrega pruebas al paso
Foundation existente de approved draft, sin nuevo workflow.

FunnelReviewIdentity no registra rutas ni hooks ni se carga desde el bootstrap.
Solo WP-CLI + BAKATA_CI_FIXTURES=1 + localhost. Verifica principal WordPress
actual, manage_options y edit_products, nonce ligado a acción/candidato/digest,
esquema sintético y digest recalculado de la propuesta del productor confiable.
El usuario proviene de get_current_user_id; no acepta actor_ref de cliente.
Rechaza acciones comerciales, cambio de contenido, modo observado y falta de
elegibilidad fixture. Devuelve intención de revisión sin persistir ni mutar Woo.

El nonce WP evita CSRF en el contexto correspondiente, no es prueba de humanidad,
firma de evidencia, autorización de gasto ni recibo de un solo uso. WP-CLI
simula identidades con wp_set_current_user; esto prueba capacidades, no login
HTTP real ni distinción entre agente y humano. Un endpoint futuro debe resolver
identidad/sesión real, separar servicio y revisor, y revalidar propuesta privada
y cabeza del ledger dentro de la operación persistente. No aceptar una
intención de CI en DecisionLedger, FixtureReviewLedger ni ApprovedDraftSandbox.
No se monta SQLite en WordPress ni se exponen secretos.

La prueba integrada usa el preview BIF-10B real de CI, comprueba principal
administrador, rechaza nonce inválido, cambio de acción, aprobación comercial,
contenido alterado, modo observado, anónimo y suscriptor con nonce propio.
Comprueba que no crea productos ni recibos; mantiene prueba independiente de
borrador aprobado. Pendiente CI, aceptación de sesión HTTP, persistencia
autenticada, evidencia observada e identidad humana verificable. Sin producción,
AWS, gasto, despliegue ni endpoint de escritura.

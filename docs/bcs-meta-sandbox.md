# BCS — Sandbox de Meta y gestión de secretos

Estado: preparación reproducible **sin mensajes reales**. `live_send=false`,
`campaigns=false`, `auto_reply=false` y `order_writes=false` por defecto. No se
conecta ningún número comercial ni se generan gastos sin autorización
explícita.

## 1. Diagnóstico sin exponer valores

`MetaSandboxReadiness` (`src/WhatsApp/Meta.php`) produce solo nombres y
booleanos:

| Requisito | Tipo | Fuente |
|---|---|---|
| `ACCESS_TOKEN` | secreto | constante `BAKATA_BCC_ACCESS_TOKEN` o variable de entorno |
| `APP_SECRET` | secreto | `BAKATA_BCC_APP_SECRET` |
| `VERIFY_TOKEN` | secreto | `BAKATA_BCC_VERIFY_TOKEN` |
| `phone_number_id` | configuración | opciones del plugin (número de prueba) |
| `waba_id` | configuración | opciones del plugin |
| `webhook:public_https` | endpoint | URL HTTPS pública del webhook |
| `webhook:subscribed`, `sandbox:test_number`, `sandbox:authorization` | manual | No verificable sin Meta/autorización |

La bandeja BCC muestra «Sandbox Meta: Prerrequisitos completos / Configuración
incompleta» con el resumen de nombres faltantes. **Nunca** muestra valores.
`ready` significa configuración presente, no credenciales válidas: validarlas
requiere una llamada a Meta, que no se hace sin autorización.

## 2. Gestión de secretos

- Solo `wp-config.php` (constantes) o variables de entorno. Nunca en la base de
  datos, opciones, Git, PRs, logs ni capturas.
- El plugin no consulta metadatos de instancia ni asume roles cloud: las
  credenciales de corta duración se inyectan desde el entorno aprobado.
- Rotación: revocar en Meta, actualizar el secreto, reiniciar servicios, verificar
  que el diagnóstico siga mostrando el requisito como configurado (sin valor).
- `secretStatus()` y `MetaSandboxReadiness` son los únicos resúmenes permitidos.
- Un secreto ausente nunca se registra con su valor; solo su nombre.

## 3. Webhook

1. URL pública HTTPS (por ejemplo `https://<dominio>/wp-json/bakata-bcc/v1/webhook`).
2. Verificación GET: Meta envía `hub.mode=subscribe`, `hub.verify_token` y
   `hub.challenge`; el plugin responde el challenge solo si el token coincide
   (`WebhookSecurity::handshake`).
3. Eventos POST: se valida `X-Hub-Signature-256` HMAC-SHA256 con `APP_SECRET`
   sobre el cuerpo **crudo**, antes de normalizar. Firma inválida → 403.
4. Suscripción al campo `messages` en la app/WABA de prueba.
5. Límites: cuerpo máximo 3 MiB; eventos se persisten deduplicados por
   `event_key`; los payloads se redactan (sin teléfono completo).

## 4. Plantillas

- El catálogo y la API existen (`TemplateCatalog`, `CloudApi::templates`).
- Crear/sincronizar plantillas requiere WABA y aprobación de Meta.
- No se envía ninguna solicitud mientras falten credenciales.
- Las plantillas de marketing exigen consentimiento y validación legal previa.

## 5. Procedimiento de prueba (fixtures, sin envío)

1. Configurar secretos de prueba y `phone_number_id` del número de test.
2. Servir el webhook por HTTPS (túnel controlado o sandbox autorizado).
3. Suscribir la app de prueba al campo `messages`.
4. Enviar un mensaje desde el número de prueba autorizado.
5. Verificar: recibo en `inbox` con firma válida, contacto por BSUID/hash,
   conversación abierta, borrador `suggested` sin envío y auditoría sin PII.
6. Repetir el mismo evento: no debe duplicarse.
7. Ejecutar `test-bcc-meta`, `test-bcc-inbound`, `test-bcc-autoreply`,
   `test-bcc-identity`, `test-bcc-faq`, `test-bcc-order-lookup` y
   `test-bcc-control-contract`.

## 6. Activación gradual

| Etapa | Banderas | Requisito |
|---|---|---|
| 0. Simulación | todas `false` | Fixtures y transporte simulado |
| 1. Borradores supervisados | `auto_reply=false`, `live_send=false` | Operador revisa la bandeja |
| 2. Auto-respuesta encolada | `auto_reply=true`, `live_send=false` | Intent service sujeto a Dispatcher |
| 3. Envío a número de prueba | `live_send=true` | Credenciales de test, presupuesto mínimo, autorización |
| 4. Escrituras de pedido | `order_writes=true` | Reglas de recaudo, autorización específica |
| 5. Campañas | `campaigns=true` | Consentimiento, plantillas aprobadas, validación legal |

Cada etapa exige la anterior verificada y puede detenerse con el kill switch.
Ver `docs/bcs-go-no-go.md` y `docs/bcs-operations-runbook.md`.

## 7. Rollback

- Kill switch inmediato (`BAKATA_BCC_KILL_SWITCH` u opción).
- Apagar `live_send`, `auto_reply`, `campaigns`, `order_writes`, `ai_external`.
- Los envíos ambiguos no se reintentan a ciegas: conciliación manual.
- Revocar el token en Meta si se sospecha compromiso.

## 8. Limitaciones

- Sin WABA/número/token/dominio no se valida el sandbox real; el adaptador y la
  firma se prueban con fixtures firmados.
- La disponibilidad de modelos o tarifas de Meta cambia: el rate card se
  versiona (`infra/bcs/rate-card.json`).
- La aprobación legal de textos y plantillas es previa a cualquier campaña.

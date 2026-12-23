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

### 2b. Canal seguro: el operador nunca entrega secretos por chat, GitHub ni BAB

Los valores **no** deben pasar por esta conversación, un issue/PR, BAB, correo
ni capturas. A5 no recibe secretos y no los necesita para operar.

1. El operador abre una sesión autorizada en el host (SSM/terminal aprobado).
2. Edita `wp-config.php` del release (o el entorno del contenedor aprobado) con
   los valores reales; no los pega en ningún canal compartido.
3. Verifica solo por booleanos, desde el host autorizado:

   ```powershell
   docker exec <contenedor-wp> php /var/www/html/wp-content/plugins/bakata-core/bin/meta-readiness.php
   # JSON con items booleanos; exit 0 solo si los prerrequisitos están completos
   ```

   La bandeja muestra el mismo resumen («Sandbox Meta: Prerrequisitos
   completos / Configuración incompleta») sin valores.
4. Al terminar el sandbox: revoca el token en Meta, rota `APP_SECRET` si aplica y
   vuelve a verificar que el diagnóstico refleje la ausencia.
5. Si un valor se filtró: revócalo en Meta de inmediato; no se intenta “limpiar”
   el historial de chat, Git o BAB.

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

## 5b. Guía exacta del operador

Valores entre `<>` son marcadores: nunca escribir secretos reales en Git,
issues, logs ni capturas.

### A. En Meta (sandbox, sin clientes reales)

1. `developers.facebook.com` → crear app tipo Business.
2. Añadir el producto WhatsApp y usar el número de prueba.
3. Copiar `Phone number ID` y `WhatsApp Business Account ID`.
4. Generar un token de sistema (o usar el temporal del sandbox) con el permiso
   `whatsapp_business_messaging`.
5. Copiar `App secret` desde Configuración → Básica.
6. Elegir un verify token propio, aleatorio y largo (32+ caracteres).

### B. Guardar secretos (host, nunca base de datos ni Git)

En el `wp-config.php` del release o como variables del contenedor aprobado:

```php
define('BAKATA_BCC_ACCESS_TOKEN', '<access-token>');
define('BAKATA_BCC_APP_SECRET', '<app-secret>');
define('BAKATA_BCC_VERIFY_TOKEN', '<verify-token>');
```

Verificar en la bandeja: «Secretos configurados: 3 de 8» (los demás son de IA y
hash) y que ningún valor se muestre.

### C. Configuración no secreta

Admin → **BCC WhatsApp** → Configuración segura: guardar `Phone number ID` y
`WABA ID` (solo dígitos). El diagnóstico «Sandbox Meta» debe pasar a
**Prerrequisitos completos** cuando el webhook HTTPS esté definido.

### D. Webhook HTTPS

La URL es `https://<dominio>/wp-json/bakata-bcc/v1/webhook`.

```powershell
$verify = $env:BAKATA_BCC_VERIFY_TOKEN
curl.exe -sS "https://<dominio>/wp-json/bakata-bcc/v1/webhook?hub.mode=subscribe&hub.verify_token=$verify&hub.challenge=12345"
# Salida esperada: 12345
```

Luego en Meta App → WhatsApp → Configuration → Webhook: URL + verify token →
«Verify and save», y suscribir el campo `messages`. Un token incorrecto debe
responder 403.

### E. Validación con fixtures (sin envío real)

1. Enviar un mensaje desde el número de prueba al número del sandbox.
2. Comprobar en la bandeja: conversación abierta, mensaje recibido, borrador
   `suggested`, sin ningún envío de vuelta.
3. Repetir el mismo evento: no debe duplicarse.
4. Probar firma inválida (403) y válida con las suites `test-bcc-meta` y
   `test-bcc-inbound`.
5. Mantener `auto_reply=false`, `live_send=false`, `campaigns=false`,
   `order_writes=false`, `ai_external=false`.

### F. Criterios de aceptación

- [ ] Tres secretos configurados sin exponer valores.
- [ ] `Phone number ID` y `WABA ID` guardados y validados.
- [ ] Handshake 200 con challenge correcto; 403 con token incorrecto.
- [ ] POST con firma válida aceptado; firma inválida 403.
- [ ] Evento duplicado rechazado.
- [ ] Bandeja sin teléfono completo ni cuerpos en auditoría.
- [ ] Todas las banderas comerciales en `false` antes de pedir autorización.

## 5c. Verificación previa en WordPress real, sin Meta

Antes de usar credenciales de sandbox conviene probar el plugin sobre una pila WordPress + WooCommerce + MariaDB
descartable (nunca sobre una tienda real). Meta no interviene: el HTTP saliente se intercepta con `pre_http_request`
y el envío en vivo queda apagado en la prueba HTTP.

| Qué | Cómo | Cubre |
|---|---|---|
| Receta del CI | `docker compose run --rm -T -e BAKATA_BCC_VERIFY_TOKEN=runtime-verify -e BAKATA_BCC_APP_SECRET=runtime-secret cli wp eval "$(tail -n +2 scripts/test-bcc-runtime.php)"` | Esquema, REST, privacidad, retención, cron |
| Worker sobre `$wpdb` | `docker compose run --rm -T cli wp eval "$(tail -n +2 scripts/test-bcc-wp-e2e.php)"` | Webhook firmado → inbox → conversación → respuesta del agente → envío (Graph interceptado) → acuse; tope diario, kill switch, pantallas de admin, eraser de WordPress |
| Capa HTTP | `BCC_COMPOSE="docker compose …" BCC_WP_URL=… BCC_ADMIN_USER=… BCC_ADMIN_PASS=… bash scripts/bcc-wp-e2e.sh` | Apache + `wp-json`, HMAC por HTTP, `wp cron event run`, handlers `admin_post` con sesión real, nonce falso/ausente, usuario anónimo y suscriptor, UTF-8 inválido |
| Concurrencia en MariaDB | `scripts/bcc-mariadb-stress.php` (ver runbook) | Exactly-once, tope exacto, lease, borrado concurrente |

Resultado de referencia (WordPress 7.1.5, WooCommerce 11.3.1, MariaDB 11.4): receta del CI y E2E pasan; la capa HTTP
da 36 de 36. Lo que **sigue siendo manual y necesita credenciales** es exactamente la sección 5b (F): suscripción
del webhook en Meta, mensaje de prueba entrante/saliente con el número de test, aprobación de plantillas y la
autorización de la etapa 3 de la activación gradual. Ningún script de este repositorio llama a Meta con un token.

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

## 9. Resultado de la prueba real con Meta (sandbox, 2026-12-23)
Probado con una app de desarrollo, el número de prueba de Meta y un número personal como destinatario.

| Qué | Resultado |
|---|---|
| Verificación del webhook por túnel HTTPS | OK (tras corregir que el desafío debe salir como `text/plain`, sin comillas) |
| Firma `X-Hub-Signature-256` con el app secret real | OK |
| `TemplateCatalog::sync` contra la API real | OK (5 plantillas) |
| Registro del número de prueba (`POST /{id}/register`) | Necesario: sin él, `133010 Account not registered` (el plugin lo trata como error final, sin reintento) |
| Envío desde el plugin | Aceptado por Meta (`sent`). La entrega exige que la cuenta tenga el negocio verificado; si no, Meta responde después con `131031` |
| Aviso `failed` real aplicado a la fila del outbox por su `biz_opaque_callback_data` (`outbox:<id>:<token>`) | OK: `status=failed`, `error_code=131031` |
| Mensaje entrante real (con `from` y `from_user_id`) | OK tras unificar contactos por teléfono y BSUID |

Lecciones:
- Con la app **sin publicar** Meta no entrega eventos reales al webhook; solo aparecen en la tabla *Revisa los webhooks de prueba* del panel de la app. Para recibir estados reales hay que publicar la app.
- `health_status` del número (`GET /{phone-number-id}?fields=health_status`) explica los bloqueos (141006 pago, 141010 verificación, 131000 perfil incompleto) y no se ve desde el plugin; conviene mostrarlo en el panel de administración.
- Una cuenta no verificada queda restringida aunque el número de prueba esté conectado: la verificación del negocio es previa a cualquier envío.

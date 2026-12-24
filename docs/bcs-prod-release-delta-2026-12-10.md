# BCS — Delta de despliegue y onboarding Meta guiado (2026-12-10)

Estado: análisis de solo lectura. No se accedió a PROD ni se desplegó nada.
`activation=false` en todas las banderas comerciales.

## 1. Identidad de la release `ba9677ab`

`ba9677ab` **no es un commit**: es el digest del artefacto runtime
(`runtime_sha256`) de la release registrada en
`infra/ops-control/technical-window-release-digests-v1.json`:

```
release_name  = 389985347c93658fc083a8c86bd67904b5294eac-ba9677ab07fd…
runtime_sha256 = ba9677ab07fd6652a09de654c13170d0304db955e97c5d29145d46a6f0610c7d
```

El SHA de código de esa release es `389985347c93658fc083a8c86bd67904b5294eac`
(merge de #458, 2026-12-09 19:58 -05). Verificado con `git fetch` y `git log`.
La comparación siguiente es `git diff 3899853..main` limitada a rutas BCS.

## 2. Presente ya en la release `3899853` (runtime `ba9677ab`)

- Módulo completo `wp-content/plugins/bakata-core/src/WhatsApp/` existente:
  `Store`, `Policy`, `Outbox`, `Commerce`, `Inbound`, `Marketing`, `Admin`,
  `Runtime`, `Meta`, `Config`, `Contract`, `DryRun`, `Automation`,
  `AgentProviders`, `Bedrock`, `Control`, `Assist`, `Catalog`.
- `wp-content/plugins/bakata-core/bin/bcs-control-projection.php`.
- `services/contracts/bcs/control-projection-v1.schema.json` (versión inicial).
- `Inbound.php` idéntico a `main`: la release ya incluye el estado actual de
  entrada (borradores, media, CSAT, contacto en contexto).

## 3. Solo integrado en `main` (delta a desplegar)

| Grupo funcional | Archivos principales |
|---|---|
| Observabilidad Action Scheduler | `src/Observability/ActionScheduler.php`, `bin/action-scheduler-observability.php`, `infra/ops-control/action_scheduler.py`, `services/contracts/action-scheduler/control-aggregate-v1.schema.json` |
| Transporte Control | `infra/ops-control/collect_bcs.py` (descubrimiento `bakata.release`, `read_export`, `read_scheduler`) |
| Export privado de la proyección | `ControlProjection::exportTo` (atómico 0640, sin symlinks) + hook horario opt-in `BAKATA_BCS_EXPORT_DIR` en `Runtime` |
| Consumo de recomendaciones | `AuthorizedRecommendationJoin` delega en `CustomerServiceCatalogReader::joinFact`; hechos v1 sin `supplier_store_id` se abstienen (`supplier-store-unbound`) |
| Proyección Control | `src/WhatsApp/Control.php` (satisfacción + métricas), `services/contracts/bcs/control-projection-v1.schema.json` |
| Administración | `src/WhatsApp/Admin.php` (onboarding, FAQ, etiquetas, plantillas, horarios/tono) |
| Asistencia y posventa | `src/WhatsApp/Assist.php` (contexto de venta, objeciones, garantías/devoluciones, aprendizaje, análisis, etiquetas) |
| Catálogo y agente | `src/WhatsApp/Catalog.php` (lookup de pedido, Intelligence, checkout seguro) |
| Bedrock acotado | `src/WhatsApp/Bedrock.php`, `Config.php` (cuota diaria, breaker, precios) |
| Política y plantillas | `src/WhatsApp/Policy.php`, `Commerce.php`, `Marketing.php` (allowlist, horario configurable) |
| Meta y diagnóstico | `src/WhatsApp/Meta.php` (`MetaSandboxReadiness`, `MetaOnboarding`) |
| Pruebas y documentación | `scripts/test-bcc-*.php`, `scripts/test_bcs_*.py`, `docs/bcs-*.md`, `docs/action-scheduler-observability.md` |

**Migraciones de base de datos en el delta: ninguna.** `Store.php`, `Schema` y
`Migrator` no cambian. La satisfacción usa la tabla `meta` existente y las
métricas solo agregan campos a la proyección.

## 4. Delta de despliegue (operador autorizado)

Precondiciones: objetivo comercial aprobado, Full CI verde del SHA exacto,
backup verificado, ventana y autorización de despliegue (BPR/BCO). No ejecutar
desde un checkout sucio.

```powershell
# 1. Identidad
git fetch origin main
git checkout <SHA_APROBADO>
python scripts/bci.py full          # debe terminar en success

# 2. Backup + release inmutable según docs/bakata-control.md y docs/bpr-*.
# 3. Desplegar con el ejecutor autorizado (no editar archivos en el host).
# 4. Smoke de solo lectura:
docker compose -p <proyecto-wp> exec -T wordpress php /var/www/html/wp-content/plugins/bakata-core/bin/bcs-control-projection.php
docker compose -p <proyecto-wp> exec -T wordpress php /var/www/html/wp-content/plugins/bakata-core/bin/action-scheduler-observability.php < /dev/null
```

Smoke esperado:

- El plugin carga sin fatal y la página BCC es accesible con
  `manage_woocommerce`.
- `bcs-control-projection.php` responde `0` con JSON y `3` si aún no hay
  proyección publicada.
- `action-scheduler-observability.php` responde `0` con `total/pending/...` y
  `runner=unknown` si no se aporta estado; **no** ejecuta la cola.
- Control lee la opción por el colector y muestra «Sin verificar» o el resumen,
  nunca ceros ficticios.
- Sin mensajes enviados: `live_send`, `campaigns`, `auto_reply`, `order_writes`,
  `ai_external` permanecen `false`.

Rollback: restaurar el puntero de release anterior según el procedimiento BPR;
no borrar la DLQ ni tocar Action Scheduler.

## 5. Onboarding Meta guiado para el operador

La referencia exacta está en `docs/bcs-meta-sandbox.md` (§5b). En la bandeja,
`MetaOnboarding` muestra 8 pasos con estado automático 0/8 → 4/8 y 4 pasos
manuales explícitos.

| Paso | Acción del operador | Estado esperado en la bandeja |
|---:|---|---|
| 0 | Abrir Conversaciones → Estado y conexión | 0/8 |
| 1 | Crear app Meta tipo Business + producto WhatsApp | manual pendiente |
| 2 | Guardar `ACCESS_TOKEN`, `APP_SECRET`, `VERIFY_TOKEN` en `wp-config`/entorno | 1/8 (credenciales) |
| 3 | Guardar Phone number ID y WABA ID en Ajustes → Datos de Meta | 2/8, 3/8 |
| 4 | Publicar el webhook HTTPS | 4/8 |
| 5 | Meta → Webhook → Verify and save + suscribir `messages` | manual pendiente |
| 6 | Enviar mensaje desde el número de prueba | manual pendiente |
| 7 | Verificar conversación + borrador, sin envío | manual pendiente |
| 8 | Solicitar autorización para activación gradual | manual pendiente |

Verificación del handshake (sin imprimir el token):

```powershell
$verify = $env:BAKATA_BCC_VERIFY_TOKEN
curl.exe -sS "https://<dominio>/wp-json/bakata-bcc/v1/webhook?hub.mode=subscribe&hub.verify_token=$verify&hub.challenge=12345"
# Salida esperada: 12345
```

Criterios de aceptación: tres secretos configurados sin exponerse, IDs
guardados, handshake 200/403 correcto, firma inválida rechazada, evento
duplicado no duplicado, bandeja sin teléfono completo. Cualquier envío real
queda sujeto a autorización explícita.

## 6. Coordinación de contratos

- **#474 (A1):** ACK recibido. Se implementa `policy_hold_exact=false` para la
  cota inferior basada en hooks (el estado del runner no expone filas), y
  `true` solo para el cero exacto de una decisión fresca sin hold (#493).
- **#475 (A3):** prefijo `wp_`, cuatro tablas AS y semántica confirmados. El
  helper solo consulta la tabla de acciones y usa `$wpdb->prefix`.
- **#403 (A1):** transporte BCS documentado; Control ya consume la proyección.
  Falta ACK explícito de A1 para cerrar.
- **#459 (A2):** criterio `customer-recommendation-criterion-v1` publicado;
  falta respuesta de A2 a las preguntas de unión/autorización.

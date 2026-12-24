# BCS — Plan GO/NO-GO de activación

Fecha: 2026-12-09. Estado actual: **NO-GO para mensajería real**. El MVP
offline está implementado y probado; faltan credenciales, sandbox de Meta,
autorización de gasto y validación legal.

## Veredicto por capacidad

| Capacidad | Veredicto hoy | Motivo |
|---|---|---|
| Motor determinista, reglas, FAQ, herramientas de solo lectura | GO (offline) | Pruebas PHP locales pasan |
| Webhook Meta firmado | GO (fixtures) | Firma y handshake probados; falta endpoint público |
| Envío real WhatsApp | NO-GO | Sin WABA, número, token, app secret ni autorización de gasto |
| Bedrock | NO-GO | Sin credenciales AWS ni presupuesto autorizado; fallback probado |
| Escrituras de pedido (COD/cancelación) | NO-GO | Apagadas por defecto; requieren reglas de recaudo y autorización |
| Campañas / carrito | NO-GO | Requieren consentimiento, plantillas aprobadas y validación legal |
| Plano asíncrono AWS | NO-GO | IaC lista e inactiva; no desplegar sin gates |

## Gates obligatorios

| Gate | Criterio | Evidencia |
|---|---|---|
| G1 Código | Suite BCC/BCS completa + `bci.py fast` + `bci.py full` verde en el SHA | Checks del PR |
| G2 Credenciales | App Meta, WABA, número de prueba, token, app secret y dominio HTTPS en secretos administrados | Configuración verificada sin exponer valores |
| G3 Sandbox Meta | Mensaje de prueba enviado/recibido con número de test y webhook firmado end-to-end | Logs redactados + recibos |
| G4 Legal/privacidad | Textos, plantillas, consentimiento y retención revisados para Colombia (Ley 1581/2012, 2300/2023) | Revisión documentada |
| G5 Finanzas | Decisión del operador sobre el monto mensual (0 = sin tope, el valor por defecto) y presupuesto por conversación; alarmas y breaker configurados | `monthly_budget_minor`, `ai_budget_micros_usd`, tarifas |
| G6 Operación | Runbook: pausa, kill switch, rollback, contacto responsable, ventana | `docs/bcc-progress.md`, este plan |
| G7 Seguridad | Revisión de firma, IDOR de pedidos, inyección de prompt, rate limits y secretos | Pruebas `test-bcc-*` (incl. `test-bcc-rest`, `test-bcc-meta`, `test-bcc-phone-only`) + revisión |

## Secuencia de activación propuesta

1. **Sandbox sin efecto comercial:** webhook con número de prueba,
   `live_send=false`, `order_writes=false`, `ai_external=false`.
2. **Envío de servicio a número de prueba:** `live_send=true` únicamente con
   credenciales de test, presupuesto mínimo y breaker activo.
3. **Consulta de pedidos autorizada** en lecturas, con identidad de dos
   factores ya probada.
4. **IA opcional** (Bedrock) con presupuesto explícito y fallback forzado.
5. **Escrituras de pedido / campañas:** solo con autorización específica,
   reglas de recaudo y validación legal (no incluidas en el MVP).

Cada paso exige el anterior verde y puede detenerse con el kill switch
(`BAKATA_BCC_KILL_SWITCH` o la opción `bakata_bcc_kill_switch`).

## Rollback

- Kill switch inmediato: detiene envío, campañas, IA y agentes.
- `live_send=false`, `campaigns=false`, `order_writes=false`,
  `ai_external=false` en configuración.
- Outbox ambiguo no se reintenta a ciegas: conciliación manual.
- El stack serverless opcional se elimina desplegando `Activation=false`;
  la DLQ se revisa antes de borrar.

## Criterio de NO-GO

Es NO-GO si falta cualquier gate, si una prueba falla, si no hay evidencia
del SHA exacto, si el presupuesto es indeterminado o si la identidad de
pedidos puede eludirse. El costo cero de infraestructura no es evidencia de
seguridad.

# Auditoría MVP Bakatá — 2026-12-02

## Dictamen

**NO-GO comercial.** No se reproduce ningún defecto P0/P1 de implementación en las pruebas ejecutadas. Sí siguen abiertos bloqueos P1 de preparación y evidencia: sandbox de pagos, staging privado, ciclo de pedido/pago/reembolso, recuperación remota, aprobación comercial/legal y autorización del propietario. Una CI verde no los sustituye.

## Repositorio y coordinación

- Repositorio: `donardi-1997/bakata`; rama de auditoría local `audit/mvp-rc-findings`, base `main` en `0a7b7e8bdaf95ad6a48e570a790a908cf36f6030` (merge PR #136).
- Revisados `AGENTS.md`, arquitectura/Compose, workflow `.github/workflows/ci.yml`, `docs/mvp-rc-checklist.md`, scripts de bootstrap/backup y suites de tienda, WooCommerce y BCC.
- PR #137 (`bakata-nightly/rc-mvp`) prepara alertas SNS para fallo de backup; no dupliqué el cambio. CI pasó en `5ee01aa8` (`46873728333`).
- PR #138 (`codex/rc2-commercial`) documenta gates comerciales, pagos colombianos y borradores legales; no dupliqué su trabajo. Su CI seguía en curso al consultarlo. No se seleccionó ni habilitó proveedor.
- El informe preexistente no rastreado `docs/qa-release-audit-2026-12-02.md` se preservó sin cambios.

## Hallazgos priorizados

| Prioridad | Evidencia / reproducción | Impacto, causa y cierre |
|---|---|---|
| **P1 — externo, bloquea GO** | `docs/mvp-rc-checklist.md`: staging privado, pagos/sandbox, conciliación, restauración remota/RPO-RTO y rollback no acreditados. El E2E del checkout se detiene antes de enviar el pedido. | No se puede demostrar el ciclo comercial real ni recuperación operativa. No es un fallo local corregible sin identidad/decisión del propietario, sandbox y recursos autorizados. Mantener proveedores, producción y despliegues apagados; cerrar con ensayos autorizados y evidencia aislada. |
| **P1 — externo, bloquea catálogo/venta** | Checklist y PR #138: no hay aprobación verificable SKU a SKU de costos, stock/frescura, margen, logística, derechos de imágenes y condiciones legales finales. | Riesgo de publicar precio, inventario o promesas incorrectas. Requiere fuentes y aprobaciones comerciales/legales; los fixtures son sintéticos y no prueban estas condiciones. |
| **P2 — cobertura** | Pruebas browser ejecutadas aquí solo cubrieron homepage sin catálogo en 320/768/1440 px y axe automatizado. El checklist declara pendientes lectores de pantalla y navegador asistivo manual. | Axe no demuestra uso real con AT. Cerrar con matriz manual de teclado/lector/navegadores en staging aprobado; no se simularon esas tecnologías. |
| **P2 — compatibilidad de entorno de prueba, no defecto de producto** | En Windows, `scripts/bootstrap.sh` falló al ejecutar `docker compose exec ... test -f /var/...`: Git Bash convirtió rutas Unix. `MSYS_NO_PATHCONV=1` permitió completar bootstrap. | La conversión de argumentos de MSYS causa falsos negativos del harness Windows; no se reprodujo en CI Ubuntu. El mismo contenedor tenía los archivos correctos y WP-CLI lo instaló. Para repetir localmente, definir `MSYS_NO_PATHCONV=1` además de `COMPOSE_PROJECT_NAME=bakata-audit`. No cambiar código de producto por este síntoma. |

No se confirmó bug P0/P1 de permisos, checkout, catálogo o webhook a partir de esta pasada; esto **no** equivale a pentest ni valida integraciones reales.

## Evidencia ejecutada

- GitHub CI de `main` en SHA `0a7b7e8`: `Foundation checks` exitoso, run `46869930218`. PR #137 en `5ee01aa8`: `Foundation checks` exitoso, run `46873728333`.
- Bootstrap aislado: proyecto `bakata-audit`, volúmenes separados, URL/puerto local `18080`, credenciales `.env` ficticias. WP `7.1.5`, WooCommerce `11.3.1`, `bakata-core` y tema `bakata` instalados/activos; MariaDB `healthy`.
- Homepage con Playwright y axe en 320, 768 y 1440 px: HTTP 200, header presente, sin desbordamiento horizontal, violaciones axe, errores JS ni respuestas HTTP fallidas.
- PHP lint del tema y plugin completo: sin errores de sintaxis.
- 13 suites PHP offline pasaron: supplier (29 checks), analytics foundation/runtime/privacy/commerce/adapters/retention, pricing (276), inventory preview (40), inventory/import (23), order preview (28), fulfillment (36) y webhook receipts (29).
- Suites offline BCC/WhatsApp adicionales pasaron: fundamentos, agente/media, comercio, E2E, inbound, logística/marketing/métricas, Meta adapter, policy/outbox, privacidad/retención y store. En el WP/Woo aislado también pasó `scripts/test-bcc-runtime.php` (webhook firmado y deduplicado en MariaDB, privacidad, capabilities, Woo CRUD en lectura, outbox simulado y retención). Ningún mensaje real fue enviado.
- Comprobaciones estáticas: JS seleccionados, JSON de tema, scripts shell, Compose, selector de disclosure y design tokens/contraste pasaron.
- `npm audit --prefix qa --audit-level=high`: **0 vulnerabilities**.
- Bootstrap mostró un warning de PHP por `HTTP_HOST` ausente en WP-CLI y un notice de traducciones de WooCommerce durante activación; no aparecieron errores JS/HTTP al visitar homepage. Se registran, no se silencian ni se consideran fallo reproducido de petición web.

## Límites / siguiente ejecución

- No se ejecutaron pagos, pedidos enviados, mensajes, campañas, publicaciones, proveedor, AWS ni despliegues.
- El entorno local de homepage estaba vacío; las pruebas con fixtures y los recorridos de productos, carrito, checkout, cuenta y administración dependen de CI aislado y no sustituyen sandbox de pagos.
- No se ejecutó en esta máquina la suite Playwright completa de CI (los scripts existentes apuntan a `localhost:8080`, ocupado por otro servicio; no se alteró ese servicio). La CI de `main` es evidencia separada.
- No se ejecutó restore remoto, benchmark de carga representativo, prueba real de tecnologías asistivas, auditoría externa, ni escaneo de imagen Docker.
- Repetir auditoría afectada después de merge de PR #138 y exigir CI verde en el SHA exacto del candidato. Revisar también sus cambios legales y de selección de sandbox; no habilitar Dropify hasta verificar build autorizado, TLS, HPOS y Blocks.

## Resultado

No se justifican cambios de producto ni pruebas de regresión nuevas en esta pasada porque no se aisló un bug reproducible que corregir. Los gates P1 externos permanecen abiertos; conservar **NO-GO**. No crear ni fusionar PR de auditoría sin un cambio revisable adicional. Esta auditoría no constituye aprobación comercial.

# Auditoría MVP Bakatá — 2026-12-02

## Dictamen

**NO-GO comercial.** No se reproduce ningún defecto P0/P1 de implementación en las pruebas ejecutadas. Sí siguen abiertos bloqueos P1 de preparación y evidencia: sandbox de pagos, staging privado, ciclo de pedido/pago/reembolso, recuperación remota, aprobación comercial/legal y autorización del propietario. Una CI verde no los sustituye.

## Repositorio y coordinación

- Repositorio: `donardi-1997/bakata`; rama de auditoría local `audit/mvp-rc-findings`, base `main` en `0a7b7e8bdaf95ad6a48e570a790a908cf36f6030` (merge PR #136).
- Revisados `AGENTS.md`, arquitectura/Compose, workflow `.github/workflows/ci.yml`, `docs/mvp-rc-checklist.md`, scripts de bootstrap/backup y suites de tienda, WooCommerce y BCC.
- PR #137 (`bakata-nightly/rc-mvp`) prepara alertas SNS para fallo de backup; no dupliqué el cambio. CI pasó en `5ee01aa8` (`46873728333`).
- PR #138 (`codex/rc2-commercial`) documenta gates comerciales, pagos colombianos y borradores legales; no dupliqué su trabajo. CI completo pasó en `f8180b10` (run `46880388581`), `deploy_dev` quedó omitido; no se seleccionó ni habilitó proveedor.
- El informe preexistente no rastreado `docs/qa-release-audit-2026-12-02.md` se preservó sin cambios.

## Hallazgos priorizados

| Prioridad | Evidencia / reproducción | Impacto, causa y cierre |
|---|---|---|
| **P1 — externo, bloquea GO** | `docs/mvp-rc-checklist.md`: staging privado, pagos/sandbox, conciliación, restauración remota/RPO-RTO y rollback no acreditados. El E2E del checkout se detiene antes de enviar el pedido. | No se puede demostrar el ciclo comercial real ni recuperación operativa. No es un fallo local corregible sin identidad/decisión del propietario, sandbox y recursos autorizados. Mantener proveedores, producción y despliegues apagados; cerrar con ensayos autorizados y evidencia aislada. |
| **P1 — externo, bloquea catálogo/venta** | Checklist y PR #138: no hay aprobación verificable SKU a SKU de costos, stock/frescura, margen, logística, derechos de imágenes y condiciones legales finales. | Riesgo de publicar precio, inventario o promesas incorrectas. Requiere fuentes y aprobaciones comerciales/legales; los fixtures son sintéticos y no prueban estas condiciones. |
| **P2 — corregido: SEO técnico** | Reproducido con Lighthouse en homepage local: `meta-description` score 0 y SEO 0.92 por ausencia de `<meta name="description">`. Causa: el tema no emitía descripción si no había plugin SEO. | `wp-content/themes/bakata/functions.php:84-99`: descripción de portada desde el tagline, filtro, escape/contexto y no emitirla si plugin SEO conocido gestiona metadatos. Regresión `qa/performance-seo.mjs:40-47` exige exactamente una descripción no vacía ≤160 caracteres. Lighthouse posterior: SEO 1.0 y auditoría meta-description 1. |
| **P2 — riesgo de supply chain/licencias** | Docker Scout 1.24.0 sobre imágenes de `compose.yaml:9,24,38` y `services/intelligence/compose.yaml:3,15`: WordPress Apache `5514072b…` reporta 5H en expat/libfontenc/ImageMagick sin fix publicado; WP-CLI pin `fc50189…` reporta 1C/24H. El tag oficial WP-CLI actualizado a `28fe4007…` aún reporta 1C/21H, principalmente ImageMagick, OpenSSL y paquetes Alpine. MariaDB pin `3142de55…` reporta 4C/30H en `stdlib 1.24.6`, localizado por Scout en `/usr/local/bin/gosu`; varios avisos son de APIs/plataformas que gosu no expone (potencial sobreclasificación estática, no se suprimen). PHP CLI `a59cecda…` e Intelligence fixture `8e809b9c…`: 0C/0H. SBOM SPDX exactos: `licenseDeclared=NOASSERTION` en WP Apache 66/387 paquetes, MariaDB 25/216, WP-CLI 17/125, PHP CLI 30/242 e Intelligence 11/128. | No hay digest vendor candidato libre de todos los avisos: WP Apache actualiza al mismo digest; WP-CLI cambió digest pero conserva críticos/altos. No rotar a tag mutable ni construir una actualización ad hoc que rompa reproducibilidad. Mantener imágenes fijadas y servicios locales no publicados; revisar advisories/upstream y repetir Scout antes de staging. `NOASSERTION` indica metadato de licencia ausente, no infracción; completar revisión humana de dependencias/licencias. La imagen WP-CLI es herramienta CI/local; no tratar su CVE como vulnerabilidad de la tienda sin superficie de ejecución. |
| **P2 — cobertura** | Playwright/axe automatizados cubrieron la tienda vacía/poblada y flujos a 320/375/576/768/1024/1440/1920 px, según suite; las suites no reemplazan lectores de pantalla ni validación manual asistiva. | Axe no demuestra uso real con AT. Cerrar con matriz manual de teclado/lector/navegadores en staging aprobado; no se simularon esas tecnologías. |
| **P2 — compatibilidad de entorno de prueba, no defecto de producto** | En Windows, `scripts/bootstrap.sh` falló al ejecutar `docker compose exec ... test -f /var/...`: Git Bash convirtió rutas Unix. `MSYS_NO_PATHCONV=1` permitió completar bootstrap. | La conversión de argumentos de MSYS causa falsos negativos del harness Windows; no se reprodujo en CI Ubuntu. El mismo contenedor tenía los archivos correctos y WP-CLI lo instaló. Para repetir localmente, definir `MSYS_NO_PATHCONV=1` además de `COMPOSE_PROJECT_NAME=bakata-audit`. No cambiar código de producto por este síntoma. |

No se confirmó bug P0/P1 reproducible de permisos, checkout, catálogo o webhook en la pasada local. Se corrigió un hallazgo P2 SEO reproducible. Esto **no** equivale a pentest ni valida integraciones reales.

## Evidencia ejecutada

- GitHub CI de `main` en SHA `0a7b7e8`: `Foundation checks` exitoso, run `46869930218`. PR #137 en `5ee01aa8`: `Foundation checks` exitoso, run `46873728333`.
- Bootstrap aislado: proyecto `bakata-audit`, volúmenes separados, URL/puerto local `18080`, credenciales `.env` ficticias. WP `7.1.5`, WooCommerce `11.3.1`, `bakata-core` y tema `bakata` instalados/activos; MariaDB `healthy`.
- Homepage vacía (375, 1440) y poblada (320, 375, 576, 768, 1024, 1440, 1920): Playwright/axe, HTTP 200, assets/fuentes cargados, cero overflow, violaciones, errores JS o respuestas HTTP fallidas.
- E2E con fixtures locales sintéticos: shop filtros/categorías/paginación; detalle simple/variable/stock cero y add-to-cart; carrito, actualización de cantidad y cupón COP; checkout colombiano positivo y negativo; cuenta, pedidos propios, IDOR denegado, guardar perfil/dirección y logout. 320/768/1440 según suite; checkout `orderSubmitted=false` en los seis casos.
- `qa/performance-seo.mjs`: navegación/recursos locales, noindex de cuenta/carrito/checkout/búsqueda, presupuesto de hero/CSS, cero orígenes externos y descripción de portada única.
- E2E de cuenta solo usa fixture de cliente/órdenes canceladas; no registró usuarios reales ni envió correo. Checkout reportó `sendmail: ... Connection refused`; no hubo entrega de correo.
- Backup/restore drill histórico en dos proyectos Docker aleatorios y desechables (script temporal ajustó puerto ocupado): **PASS reportado**, snapshot consistente con WordPress quiesced; restauró WP 7.1.5/Woo 11.3.1, pedido sintético `pending` ID 10 y marcador de uploads. Snapshot 24 s, restore 33 s (una muestra; no SLO). El registro no conserva plataforma ni SHA del script, por lo que no demuestra soporte Windows ni el estado de la versión actual; no representa backup remoto.
- PHP lint del tema y plugin completo: sin errores de sintaxis.
- 13 suites PHP offline pasaron: supplier (29 checks), analytics foundation/runtime/privacy/commerce/adapters/retention, pricing (276), inventory preview (40), inventory/import (23), order preview (28), fulfillment (36) y webhook receipts (29).
- Suites offline BCC/WhatsApp adicionales pasaron: fundamentos, agente/media, comercio, E2E, inbound, logística/marketing/métricas, Meta adapter, policy/outbox, privacidad/retención y store. En el WP/Woo aislado también pasó `scripts/test-bcc-runtime.php` (webhook firmado y deduplicado en MariaDB, privacidad, capabilities, Woo CRUD en lectura, outbox simulado y retención). Ningún mensaje real fue enviado.
- Comprobaciones estáticas: JS seleccionados, JSON de tema, scripts shell, Compose, selector de disclosure y design tokens/contraste pasaron.
- `npm audit --prefix qa --audit-level=high`: **0 vulnerabilities**. GitHub secret-scanning API devolvió **0 alertas**. Docker Scout 1.24.0 encontró los riesgos de imagen P2 listados arriba; lectura de Go en MariaDB limitada al binario gosu y no se descartaron alertas mediante excepciones. SBOM SPDX quedaron en `C:\Users\25fel\AppData\Local\Temp\opencode\bakata-audit-review\`; se emitieron con `docker scout sbom --format spdx` desde imágenes `local://` fijadas.
- Bootstrap mostró un warning de PHP por `HTTP_HOST` ausente en WP-CLI y un notice de traducciones de WooCommerce durante activación; no aparecieron errores JS/HTTP al visitar homepage. Se registran, no se silencian ni se consideran fallo reproducido de petición web.

## Límites / siguiente ejecución

- No se ejecutaron pagos, pedidos enviados, mensajes, campañas, publicaciones, proveedor, AWS ni despliegues.
- Administración BCC/Intelligence se cubrió con las suites de contrato/runtime y CI de main; no se repitió el largo E2E `qa/intelligence-admin.mjs` local. No se hizo autenticación con lector de pantalla.
- Lighthouse single-run local antes/después (diagnóstico, throttling de Lighthouse; no SLO): rendimiento 0.97→0.99, accesibilidad 1.00→1.00, best-practices 1.00→1.00, SEO 0.92→1.00. FCP/LCP 1.825→1.730 s; Speed Index 2.283→1.863 s; TBT 135→22 ms; CLS 0→0; TTI 2.546→2.061 s. Métricas de rendimiento son una muestra y no se atribuye su variación al cambio de metadatos.
- El servicio preexistente en `localhost:8080` no se modificó: para correr QA local se usaron copias temporales con puerto `18080`; tres harnesses necesitaron conversión de `URL.pathname` para escribir reportes en Windows. No se cambiaron los tests versionados por esa adaptación.
- El restore drill local no valida restore remoto/cifrado desde S3, writers externos, cron/CLI paralelo, ensayo de rollback, perfil de consultas/N+1 o carga representativa.
- No se ejecutó prueba real de tecnologías asistivas, auditoría externa ni análisis de alcanzabilidad. El escaneo CVE es una instantánea Scout 1.24.0; la salida SPDX aún tiene `NOASSERTION` y no equivale a revisión humana de licencias.
- Repetir auditoría afectada después de merge de PR #138 y exigir CI verde en el SHA exacto del candidato. Revisar también sus cambios legales y de selección de sandbox; no habilitar Dropify hasta verificar build autorizado, TLS, HPOS y Blocks.

## Resultado

La corrección SEO y su regresión están en esta rama/PR. Los gates P1 externos permanecen abiertos; conservar **NO-GO**. `checks: pass` en `46876989147` validó el primer commit de documentación; la ejecución del SHA con la corrección (`4df5bcd`, además de `f7a3ab8`) debía quedar verde antes de integrar. En ese momento `deploy_dev` quedó `skipped`; desde la transición del 2026-12-05 el job fue retirado de `ci.yml` y ya no existe un deploy automático a QA/producción. El PR de auditoría no se fusionó. Esta auditoría no constituye aprobación comercial.

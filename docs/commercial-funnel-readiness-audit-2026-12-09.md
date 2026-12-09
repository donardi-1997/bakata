# Preparación comercial: PROD vs sandbox (2026-12-09)

Estado: **NO-GO para la primera venta real**. Este documento registra una
auditoría de solo lectura y evidencia verificable; no autoriza despliegue,
cobros, conectividad ni instalación.

## Método y evidencia

- Identidad AWS de sesión: cuenta `765761474007`, us-east-1, rol SSO de
  administración (`AWSReservedSSO_CodexAdmin_...`). Solo se ejecutaron
  lecturas.
- PROD: managed node SSM `mi-071156ed6317fad48` (Online), host
  `ip-172-26-0-229`, `bakata-prod-2gb`.
- Comandos SSM de solo lectura, 2026-12-09 16:21–16:31 UTC:
  `93f5a602-0279-4afa-b945-d31412b15efe` (contenedores y `/srv`),
  `ebc323f4-a4b8-48fc-825b-95ffa2a21a06` (PHP, plugins, MariaDB, red, mounts),
  `ac240e34-7629-4db1-892a-1dc4c1ac2e07` (versiones WP, gateways,
  configuración, red interna), `8a82a715-b8d1-4f7c-9242-de5e96c3b37c`
  (adaptador, lock, marcador, mu-plugins) y
  `f87dc4fe-2dca-4aed-8846-3a4deff9b3de` (listado de respaldos).
- `ebc323f4` figura como Failed únicamente porque el último `ls` de
  `/srv/bakata/current` no existe (exit 2); su salida anterior es válida.
- No se modificaron PROD, TEST, IAM, S3, datos ni configuración.

## PROD observado

| Aspecto | Valor verificado |
|---|---|
| Host | `ip-172-26-0-229`, Ubuntu, red interna `bakata-recovery-internal-v3-20261208` (`internal=true`) |
| Contenedores | `bakata-recovery-db-v3-20261208` (MariaDB 11.4.14), `bakata-recovery-wp-v3-20261208` (PHP 8.3.37) |
| WordPress / WooCommerce | 7.1.5 / 11.3.1, home `https://bakata.store` |
| Tema / Core | Bakatá 0.1.0 / bakata-core 0.8.0 activo |
| Plugins activos | `wc-dropi-integration` 4.7.3, `woocommerce-mercadopago` 8.11.0, `woocommerce` 11.3.1; akismet y hello inactivos |
| Gateways | BACS, COD, cheque sin configurar; PayPal deshabilitado |
| Configuración | `WP_ENVIRONMENT_TYPE=staging`, `DISABLE_WP_CRON=true`, `WP_HTTP_BLOCK_EXTERNAL=true` |
| WP publicado | Sin puerto de contenedor publicado; Nginx activo en el host |
| Runtime montado | Release `ee6bccce...-80a3c10a5b5d...` (runtime digest `80a3c10a...`), assets `5e626be6...` |
| Releases | Dos releases inmutables (`80a3c10a...`, `e7361c65...`) y auxiliary `5e626be6...` |
| Control | `/usr/local/sbin/bakata-prod-release` **ausente**, `/srv/bakata/current` **ausente**, `/var/lib/bakata/production` **ausente** |
| Lock compartido | `/run/lock/bakata-candidate-ops.lock` root:root 0600 presente |
| Respaldos locales | `backup-20261209T012828Z` y `backup-20261209T130701Z` con SQL, WP, recibo y recibo de drill; **sin copia remota verificada** |

## Sandbox local de esta sesión

| Aspecto | Valor |
|---|---|
| Origen | `feat/commercial-funnel-readiness` desde `origin/main` |
| WordPress / WooCommerce | 7.1.5 / 11.3.1, tema Bakatá y bakata-core del checkout |
| Plugins comerciales | Dropify y Mercado Pago **no** instalados |
| Pagos | BACS ficticio habilitado por fixture; sin pasarela real |
| Red | Compose propio `bakata-funnel-a3`, puerto `127.0.0.1:8093`, sin datos reales |
| Cron / HTTP externo | Cron por defecto; HTTP externo permitido por el contenedor (el navegador E2E aborta orígenes externos) |
| Datos | Sintéticos; pedidos 11–14 de ensayo, todos cancelados por el verificador |

## Diferencias relevantes

| Aspecto | PROD | Sandbox | Implicación |
|---|---|---|---|
| Pago | Sin gateway habilitado; plugin MP presente | BACS ficticio | No hay ruta de pago real probada |
| Salida HTTP | Bloqueada globalmente | Permitida por el contenedor | MP no puede crear preferencias/consultar sin egress autorizado |
| Cron | Deshabilitado | Activo | Correos, estados y Action Scheduler requieren recuperación selectiva |
| Dropify | 4.7.3 activo | Ausente | Instalación/reversión comercial no ensayada |
| Red | Interna, sin puerto WP | Puente con puerto local | La conectividad del proveedor exige rediseño autorizado |
| Release | Releases inmutables, sin puntero `current` ni ejecutor | N/A | El adaptador de Control no puede desplegar todavía |
| HTTPS | Sí | HTTP local | TLS del checkout real no cubierto por E2E |

## Bloqueos para la primera venta real

1. **Pago (externo + técnico):** elegir y autorizar cuenta sandbox de Mercado
   Pago, configurar credenciales fuera de Git, habilitar el método en checkout
   Blocks/HPOS y validar webhooks, firma, idempotencia, estados, reembolsos y
   conciliación. Requiere decisión del propietario.
2. **Conectividad (técnico + autorización):** `WP_HTTP_BLOCK_EXTERNAL`
   bloquea la API de MP y el webhook necesita entrada. Diseñar allowlist
   específica por host/ruta y revisar todos los callers; no abrir la red
   interna indiscriminadamente.
3. **Cron (técnico + autorización):** clasificar WP-Cron y Action Scheduler
   por hook/efecto antes de reanudar correos y estados; no ejecutar el backlog
   completo.
4. **Ruta de despliegue (Control):** instalar y configurar el adaptador
   documentado (`/usr/local/sbin/bakata-prod-release`, identidad OIDC,
   Environment `production`, marker/journal) y resolver la ausencia del
   puntero `current`. No se debe crear otro sistema de releases.
5. **Respaldo/restore remoto (externo):** resolver formalmente el control de
   seguridad de la herramienta y obtener autorización IAM/S3 específica y
   ventana coordinada. El backup local existe; el remoto no.
6. **Dropify comercial (técnico + autorización):** candidato verificado
   `13d36e4e004cf612418b4203547ea43cf9a3333f1bd15d54ef05681a0e8342e5`
   (53 archivos); faltan transacción de instalación, rollback real, prueba en
   sandbox y autorización. PROD ejecuta 4.7.3 activo.
7. **Comercial/legal (externo):** tarifas de envío reales, impuestos,
   municipios DANE, términos y privacidad aprobados, soporte y devoluciones.

## Manifiesto del candidato (evidencia, no despliegue)

- Código: rama `feat/commercial-funnel-readiness`, SHA
  `48998f2193aef69bb4d8205e9fc947725ff871ab`; incluye #339
  (`96bb757`) y el PR #344. Full CI
  [48349173827](https://github.com/donardi-1997/bakata/actions/runs/48349173827):
  seis lanes y `checks` exitosos para ese SHA. El wrapper BCI finalizó con
  error solo por el checkout sucio de este documento; el run autoritativo
  sí aprobó. Este commit de documentación exige su propio Full CI en el PR.
- Embudo E2E local: pedido 13 con todas las comprobaciones; escenario
  negativo 14 (pago rechazado, reintento, duplicados, cancelación, stock).
- Candidato Dropify comercial: ZIP
  `13d36e4e004cf612418b4203547ea43cf9a3333f1bd15d54ef05681a0e8342e5`,
  árbol `2f4c5df05a2ab10de8fdc021623e9bfba513f7b8b38d82719dc7eeaeb4a157f6`,
  53 archivos; procedencia CI `dropify-catalog-validation` (run 48314162106).
- Runtime actual de PROD: BPR `ee6bccce...`, assets `5e626be6...`, runtime
  `80a3c10a...`. Cualquier despliegue del código nuevo requiere reconstruir la
  capa de runtime con las fuentes fijadas de Control y autorización de
  ventana; no se fabricó un artefacto desplegable sin esas fuentes.

## Verificación reproducible

```sh
# Sandbox aislado (Docker)
docker compose -p bakata-funnel-a3 up -d --wait db wordpress
# fixtures y E2E según docs/commercial-funnel-e2e.md
node qa/funnel-e2e.mjs
# verificar el pedido creado con FUNNEL_ORDER_ID
wp eval "$(tail -n +2 scripts/funnel-order-verify.php)"

# Estado de PROD (solo lectura)
aws ssm send-command --document-name AWS-RunShellScript \
  --instance-ids mi-071156ed6317fad48 \
  --parameters 'commands=["docker ps","ls -la /srv/bakata","ls -la /var/backups/bakata-prod-candidate"]'
```

No se ejecutó ningún pago real, envío al proveedor, notificación a clientes
reales ni despliegue. TEST no se modificó.

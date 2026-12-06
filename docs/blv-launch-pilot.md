# BLV — primera venta, lanzamiento piloto

Fecha: 2026-12-05. Baseline actual `main`: `88ab5db86eb335195b1c5f9c7aef50ca63dd49fc`; Foundation post-merge [47567418474](https://github.com/donardi-1997/bakata/actions/runs/47567418474) SUCCESS. #146/#166/#171/#173 están integrados como código; #173 añade compatibilidad de unidades del timestamp y evidencia de switch aislado, no una aceptación de pagos ni despliegue activo. #176 (captura coordinada de backup QA) sigue en draft: sus checks offline no significan que se haya tomado o restaurado un backup activo. Este documento supersede estados históricos contradictorios de los checklist solo en los puntos aquí verificados. NO-GO comercial hasta cerrar las puertas siguientes. El inventario de PR/Actions está en [`integration-status-2026-12-05.md`](integration-status-2026-12-05.md).

## BLV-01: evidencia actual y camino corto
- AWS inventario de lectura us-east-1: dos Lightsail running; QA y destino público histórico ambos SSM Online. No hay stack bakata-bqi-qa ni documento BQI-QA-Deploy. El workflow manual qa-deploy.yml apunta a ese stack EC2 inexistente; no ejecutarlo, no reutilizar Bakata-DeployDev. BPR promotion continúa plan-only.
- SSM QA 64fab258-ed4b-4ff4-b145-6eeab4cfad69 SUCCESS: candidate 6f4768d, nueve entradas locales, WordPress y MariaDB running; HTTPS 401, timer cron y metadata guard activos. QA Guard activo hash 0b8cd424…0afa09f; guard consolidado en main 2587aa65…485988e. No instalar ni sobrescribir candidate. MariaDB de terceros está presente en QA; presencia no constituye aprobación para producción.
- Preparación nueva: stage_consolidated toma los ocho archivos allowlist del mismo commit del paquete de código, verifica los cinco pins fuente y tres de rollback del manifiesto, exige PreferenceRecovery idéntico, conserva separado el overlay QA. El stage histórico de #156 permanece reproducible. Foundation reutiliza la prueba real de artefacto para ensayar el nuevo staging con su checkout exacto; no se añade workflow. No acredita cambio de mounts, backup operativo, migraciones, restauración o rollback real.
- Próximos gates: revisar evidencia de backup coordinado y del noveno cambio; ensayar cambio de mounts con artefactos anterior y nuevo en fixture desechable, usando el adapter existente; aceptar y ejecutar transición QA bajo lock/backup/rollback explícitos; verificar versión y destino de producción mediante inventario autorizado; aprobar ventana y promoción manual del mismo digest sin overlays QA, sin datos/secretos de QA. Nunca usar el wrapper histórico con approval=1 como mecanismo de CD.

## BLV-02: pagos, solo Mercado Pago Checkout Pro
- Evidencia histórica QA (docs/mercado-pago-qa-acceptance-2026-12-04.md): aprobado, rechazado, pendiente, cancelación, reembolso total/parcial, recuperación automática por preferencia y reintento de carrito secuencial. No reejecutar pagos por rutina.
 - Gate pendiente: callback oficial autenticado y correlacionado con consulta canónica de pago/pedido (seller, app, referencia, importe COP, ambiente), recepción repetida, firma inválida, replay y recuperación. No aceptar el retorno del navegador como pago ni un recibo duplicado como trabajo completado. Mantener Basic Auth para todo QA salvo una futura ruta exacta aprobada; no exponer un relay genérico, no abrir credenciales ni instalar un segundo gateway. Auditar plugin oficial exacto antes de elegir adapter. Verificar logs sanitizados, revocación de credenciales anteriores y cierre de restauración. Ninguna llamada al proveedor en este PR.

## Gates comerciales paralelos
| Gate | Aceptación mínima | Responsable |
|---|---|---|
| BLV-03 | 1–3 SKU autorizados, stock/costo/precio reales, margen y tarifas por destino, fotos/licencias y capacidad de despacho manual por portal Dropi; no plugin activo sin su gate | Comercial |
| BLV-04 | vendedor legal, RUT/obligaciones facturación y mecanismo DIAN/proveedor según asesor, políticas aprobadas, soporte, garantía y devoluciones | Propietario + asesor |
| BLV-05 | páginas de producto reales, consentimientos, creatividad, presupuesto y límite de pérdida aprobado, medición verificada | Comercial |
| BLV-06 | GO explícito, pedido real autorizado y conciliado, factura cuando corresponda, despacho único, atención y alertas, rollback/stop | Propietario + operación |

### Estado del checklist BLV-01–06

| Gate | Estado al baseline `88ab5db` | Pendiente verificable |
|---|---|---|
| BLV-01 — backup, rollback y QA→producción | **PARTIAL / NO-GO** | #173 valida un switch entre releases en entorno desechable. Falta backup coordinado y restore validado de forma aislada, transición autorizada del QA activo y destino/producto de producción confirmado. #176 sigue draft; no se realizó captura activa. |
| BLV-02 — checkout y pagos | **PARTIAL / NO-GO** | Hay evidencia histórica de estados y recuperación; #171/#173 añaden receipt offline y compatibilidad de timestamp. Faltan callback autenticado, correlación canónica, idempotencia/concurrencia, simulador oficial, rotación independiente y aceptación E2E. |
| BLV-03 — producto, precio, margen y despacho | **BLOCKED** | Aprobación de SKU, costo/stock/precio observados, margen/tarifas y flujo manual de despacho documentados por Comercial. |
| BLV-04 — entidad, facturación y protección al consumidor | **BLOCKED** | Confirmación de vendedor, obligaciones/RUT, factura/DIAN, garantías, devoluciones, privacidad y soporte con propietario/asesor. |
| BLV-05 — experiencia y adquisición | **BLOCKED** | Catálogo real y consentimientos; creatividades, presupuesto/pérdida máxima y medición requieren aprobación separada. No lanzar campañas. |
| BLV-06 — autorización y operación de primer pedido | **BLOCKED** | GO explícito, cobro/pedido de prueba o real autorizado, conciliación, factura, despacho único, atención/alertas y procedimiento de stop/rollback. No se ejecutó ninguna venta. |

Sin porcentajes ficticios. Sin campañas, cobros, envíos, DNS, credenciales nuevas, cambios en AWS o producción. El primer objetivo no es automatizar todo: es vender y entregar de forma segura y rentable. Las autorizaciones técnicas no sustituyen las comerciales.

## BLV-02A — native notification audit (2026-12-05)

Read-only SSM source inspections 7cc59418-fcd1-448d-b564-ff8e2e98a713, e8729557-e7c2-4beb-bdbe-c3920802452f and 1a613fde-067b-4618-89ed-cb0d845e497f succeeded on QA; installed plugin declares 8.11.0. Source review is not an installed-tree integrity attestation.

- BasicGateway registers WC_WooMercadoPago_Basic_Gateway via WC API. AbstractTransaction builds the URL with source_news; NotificationType maps Basic to ipn. NotificationFactory uses IpnNotification for merchant_order+ipn, WebhookNotification for payment+webhooks, otherwise CoreNotification. Native IPN fetches merchant order with seller token; native payment Webhook reads PHP-normalized data_id and fetches canonical payment. Neither observed path by itself demonstrated HMAC or full Bakatá correlation. Official WooCommerce guide still documents IPN; provider [IPN documentation](https://www.mercadopago.com.co/developers/es/docs/woocommerce/additional-content/your-integrations/notifications/ipn?scope=prod) explicitly says IPN cannot be authenticated with the secret and will be discontinued. [Production requirements](https://www.mercadopago.com.co/developers/es/docs/woocommerce/additional-content/goto-production) require correct notification processing.
- New receipt method accepts only POST with literal raw query data.id and type=payment on a future dedicated payment endpoint; rejects alias/duplicate/encoded/extra fields and IPN; fixed numeric resource shape. Signature and receipt use existing primitives. It is NOT an endpoint or relay; type is not signed; no body status trusted, no acknowledgement, no provider request, no reconciliation. Exact real delivery shape and availability in legacy Checkout Pro account must be verified with official simulator before adapting. No automatic downgrade to IPN or unsigned path.
- Existing preference recovery had no shared sandbox approval check at its schedule/run entry. It now requires the same QA Guard approval as checkout; test traps credential/scan/scheduling access when approval revoked, wrong host or environment. Existing schedule may remain registered; handler becomes inert until approved again. No active runtime changed. No guarantee of concurrency with native handlers or recovery after an interrupted sync.
- Critical next acceptance: verify whether application-level signed payment webhook is actually emitted with preference source_news=ipn; if necessary use supported configuration, not synthetic forwarding or bypass. In QA only, approve an exact ingress route and simulator, trusted secret outside Git, bounded raw headers/query/body, canonical payment + preference correlation, durable receipt vs processing distinction, native reconciliation and retry, no Basic Auth relaxation for other routes. Retain fallback bounded manual reconciliation; never equate receipt with paid. No callback or commercial GO claimed.

## BLV-02B — provider timestamp compatibility

Official [WooCommerce Webhooks documentation](https://www.mercadopago.com.co/developers/es/docs/woocomerce/additional-content/your-integrations/notifications/webhooks) illustrates `ts=1704908010` (10 digits), while the explanatory text describes milliseconds. The previous verifier accepted only 13 digits. Accept canonical positive 10-digit seconds and 13-digit milliseconds, normalizing solely for the bounded replay check, never for the HMAC manifest. Reject ambiguous widths, leading zero, stale/future timestamps and unit changes without resigning. Tests cover both timestamp forms through the strict payment query and receipt deduplication. Provider delivery shape and true timestamp format still require official simulator evidence; no endpoint activation or provider calls. [IPN documentation](https://www.mercadopago.com.co/developers/es/docs/woocommerce/additional-content/your-integrations/notifications/ipn?scope=prod) confirms `source_news=ipn` selects IPN exclusively; do not reinterpret IPN as authenticated Webhooks.

## BLV-02C — signed inbox and native reconciliation candidate

The follow-up adds a disabled-by-default REST ingress, durable InnoDB queue,
bounded worker/retries, strict correlation to canonical sandbox payments and a
bridge into the audited Mercado Pago 8.11.0 WooCommerce notification handler.
QA Guard requires an independent webhook policy/secret; Nginx contains only an
exact-location candidate and retains server-wide Basic Auth everywhere else.
Neither config nor runtime QA was changed. The schema requires an explicit
QA-only WP-CLI command. Offline receiver, worker, retry, guard and artifact API
contracts are in CI; the actual HPOS/stock/refund transitions through this new
adapter and official simulator remain **BLOCKED** pending OC-1/QA authorization,
callback URL configuration and evidence. Do not infer that 200 means payment
reconciled. See
[`mercado-pago-qa-webhook-inbox-2026-12-05.md`](mercado-pago-qa-webhook-inbox-2026-12-05.md).

## BLV-01 — disposable cross-release switch PASS

SSM `d33e9b7d-30ea-49cc-812d-5598fe46ed76` SUCCESS, cleanup PASS. With the shared QA lifecycle lock, an isolated fresh clone staged exact releases `42eafb28` and `57310a34` using `stage_consolidated`; both base ZIP and overlay digests were recorded. The versioned Docker adapter recreated only disposable WordPress, exercised previous→candidate→rollback→candidate in 42.16 seconds, preserving fresh synthetic pending WooCommerce order, DB/container/volume/network identities and uploads marker. Network internal, no published ports, approval=0, cached images only. The active QA container identities, candidate metadata (6f4768d, nine local entries) and HTTPS 401 were unchanged. See [sanitized evidence](evidence/blv-disposable-release-switch-2026-12-05.json). One-off provisioning caller used an additional fixture-only class loader and read-only installed WooCommerce 11.3.1 code; not an official ZIP integrity check. This closes the disposable rehearsal on the named commits only; active coordinated backup, preservation of ninth untracked file, active mount adapter and release acceptance still pending. No live rollback, deploy, commercial activity or production authorization.

# BLV — primera venta, lanzamiento piloto

Fecha: 2026-12-05. Base inventariada: `fb05d4de73714758aa3bd70a583df9b2747b74c0`; Foundation [47564204821](https://github.com/donardi-1997/bakata/actions/runs/47564204821) SUCCESS. #146/#166 integrados; #169 BIF es independiente del lanzamiento. Este documento supersede estados históricos contradictorios de los checklist solo en los puntos aquí verificados. NO-GO comercial hasta cerrar las puertas siguientes.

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

Sin porcentajes ficticios. Sin campañas, cobros, envíos, DNS, credenciales nuevas, cambios en AWS o producción. El primer objetivo no es automatizar todo: es vender y entregar de forma segura y rentable. Las autorizaciones técnicas no sustituyen las comerciales.

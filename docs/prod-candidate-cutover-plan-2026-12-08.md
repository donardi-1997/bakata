# Candidata de producción — procedimiento de corte (NO-GO)

> Histórico, sustituido tras la eliminación de Dev. Véase
> [recuperación con dos entornos](prod-recovery-two-environments.md).
> No ejecutar los pasos de sincronización o retorno a la instancia eliminada.

Esta guía **no es autorización para ejecutar el corte**. Destino previsto:
`bakata-prod-2gb` (`mi-071156ed6317fad48`); la instancia original
`bakata-dev-2gb` (`mi-03c850e1e5e8f0cc5`) sigue atendiendo producción.
No actualizar `production` en el registro ni asociar su IP estática a la
candidata durante preparación. No tocar QA.

## Antes de solicitar ventana

1. Fijar SHA exacto del despliegue y Full CI `ci.yml` con los seis lanes y
   `checks` exitosos para ese mismo SHA. Revisar digest de la release BPR y
   fonts y manifest compuesto, configuración efectiva de Compose, imagen,
   volumen, rutas de binds absolutos y permisos. El ensayo aislado no es
   recibo de instalación comercial.
2. Instalar en la candidata, mediante transacción con lock compartido,
   journal fsync y recuperación tras interrupción, el runtime completo y
   servicios **inertes**. Ensayar fallo antes/durante/después del switch,
   prueba de persistencia de DB y rollback de aplicación y datos. Validar
   recibo durable posterior al smoke; un journal `uncertain` prohíbe
   reintentos automáticos. Conservar baseline anterior hasta aceptación.
3. Recuperar selectivamente Nginx con default-deny, TLS nuevo legítimo,
   credential broker con identidad de escritura mínima y PKI nueva (sin
   copiar llaves ni credenciales de origen), backup restaurable, Control
   Host mediante asociación SSM candidata versionada (retirarla antes del
   corte; no habilitar el unit local sin identidad revisada), Intelligence
   y lector Dropi apagados. Verificar permisos/socket/roles, ausencia de egress y puertos
   antes de habilitar cualquier timer. Una prueba de WordPress con
   `X-Forwarded-Proto` no sustituye TLS real.
4. Preparar snapshot consistente y ensayar restore de **la candidata**
   en un volumen separado; medir RPO/RTO y fijar política de reversión de
   escrituras poscorte. Revisar webhooks en vuelo, pagos, WooCommerce HPOS
   y colas con estados no ambiguos. No despachar órdenes ni proveedores
   para crear datos de prueba.

## Ventana definitiva — requiere autorización específica del propietario

1. Registrar operador, timestamp, SHA/Full CI, inventario de instancias,
   IP y DNS actuales, estado de health, recibos y baseline. Bloquear
   automáticamente el corte si cualquier identidad/lock/recibo difiere.
2. Detener **solo tras autorización** nuevas entradas y productores
   comerciales en la original (webhooks, cron, lectores, jobs, pagos y
   fulfillment), preservando recibos y colas. No considerar un HTTP 200
   como prueba de quiescencia. Capturar high-water marks y contar
   órdenes/HPOS con Woo CRUD, no SQL directo sobre pedidos.
3. Crear backup final consistente de DB, uploads y configuración permitida;
   verificar integridad/digests y restaurar selectivamente en la candidata.
   Reconciliar high-water marks, deduplicación de callbacks, pedidos,
   pagos y estados de colas antes de abrir tráfico. Si divergen: NO-GO y
   mantener la original como destino.
4. Validar en red privada Nginx/TLS, WordPress admin, catálogo, medios,
   WooCommerce/HPOS y backups. Confirmar servicios comerciales inhibidos
   antes de mover IP. Registrar recibo de activación solo **después** de
   validaciones reales y transacción completa; no usar el recibo de ensayo.
5. Tras autorización final separada, transferir la IP estática, confirmar
   asociación AWS y sondas externas desde varias rutas. Habilitar en
   secuencia controlada solamente productores expresamente aceptados; los
   demás permanecen disabled. Vigilar errores, duplicados, pagos, cola,
   certificado y backups con una ventana definida.

## Reversión

- Antes de transferir IP: no cambiar routing; recuperar la original y
  liberar únicamente locks de la transacción confirmada. La candidata
  conserva journal y datos para diagnóstico.
- Después de transferir IP **sin nuevas escrituras**: detener productores,
  revertir IP a la instancia original usando identidad AWS comprobada,
  validar TLS, health y rutas; no destruir candidata.
- Después de recibir escrituras nuevas: **no** devolver IP sin una
  reconciliación de datos/órdenes/pagos y aprobación humana. Primero
  congelar entradas, preservar logs/recibos sin PII, inventariar diferencias
  mediante Woo CRUD/HPOS y decidir recuperación segura. Nunca sobrescribir
  silenciosamente una DB con un backup anterior a la primera venta.

Estado actual: **NO-GO**. Backup candidato y restore desechable aprobados;
Control Host candidato publica recurrentemente mediante SSM, sin aceptación
productiva final. Faltan instalador comercial transaccional y su recibo,
restauración final/rollback de datos, TLS público, broker/PKI operativos,
backup remoto, Intelligence/Dropi, sincronización definitiva y autorización
de IP.

# Recuperación comercial sin pérdida silenciosa de transacciones

Estado: propuesta técnica para una única ventana coordinada A1/A2; no
autorización de ejecución. PROD y TEST no fueron modificados.

## Tres resultados distintos

| Resultado | Evidencia mínima | No demuestra |
|---|---|---|
| Rollback de código | release previa verificada, contenedor recreado, imagen/binds/bytes y smoke; DB nueva compatible con código previo | DB revertida, pagos conciliados |
| Rollback de datos | snapshot íntegro restaurado y verificado en clon; versiones/esquema/CRUD | fuente productiva reemplazable sin perder deltas |
| Recuperación comercial | pedidos/pagos/reembolsos/webhooks/stock/envíos/jobs reconciliados, escrituras preservadas, backlog drenado idempotentemente, smoke y aprobación | no se deduce de HTTP 200, conteos totales ni CI verde |

Nunca llamar recuperación comercial a un puntero restaurado. El recibo del
ejecutor mantiene `commercial_recovery_verified=false`; su `verified` solo
pertenece al alcance técnico explícito. `assess_data_recovery()` es asesoría
conservadora, no detector de escrituras ni autorización: faltantes/unknown no
son ceros y **siempre** devuelve `production_automatic_restore=false`.

## Compatibilidad de migraciones

Por SHA candidato y previo, registrar WP código/`db_version`, Woo código y
`woocommerce_db_version`, plugins activos, autoridad CPT/HPOS, modo de
compatibilidad, cantidad pendiente de sincronización y verificaciones nativas
de datos. Usar CRUD Woo para pedidos, no SQL directo de pedidos.

- **Sin cambio de datos:** demostrar ausencia de callbacks/activaciones que
  escriben durante arranque, no solo ausencia de archivos de migración.
- **Expand/contract compatible:** mantener DB nueva y volver solo al código
  previo si sus lecturas/escrituras se probaron contra ese estado. Posponer
  eliminación de columnas/tablas hasta cerrar la ventana de rollback.
- **Destructiva/incompatible/desconocida:** no prometer rollback automático.
  Bloquear el switch genérico; plan específico revisado, mantenimiento y
  recuperación hacia adelante o reconciliación en clon.
- **HPOS:** sync y verify antes de cambiar autoridad; probar CRUD completo,
  metadatos, notas, pagos, reembolsos, plugins y ausencia de pendientes. No
  tratar el cambio de una opción como migración verificada ni devolver a CPT
  sin comprobar sincronización y compatibilidad del código previo.

La política `migration_policy` del ejecutor es un gate, no evidencia autónoma.
El adaptador de Control sigue pendiente de revisión/instalación autorizada.

## Mantenimiento y control temporal de escrituras

Antes del backup de ventana, A1 y A2 deben acordar y demostrar:

1. Capturar identidad ejecutada, configuración, versiones, backlog y marcas de
   agua de cada escritor; correlación única y tiempos UTC, sin datos personales.
2. Lock compartido y marcador durable; congelar deploys, importaciones,
   readmisión/rotación de identidad, edición comercial e Intelligence.
3. Mantenimiento en el perímetro que bloquee checkout, creación de pedidos y
   APIs/admin mutadores, sin exponer directamente WP. GET no implica ausencia
   de escrituras: sesiones, cron y hooks también escriben.
4. Detener/pausar y drenar bajo contrato los cron, Action Scheduler, workers,
   jobs CLI, sincronizadores Dropi, cambios de inventario, fulfillments, correos
   y emisores de mensajes; identificar accesos DB directos y procesos manuales.
   El lock por sí solo no bloquea escritores ajenos.
5. Webhooks: no responder 200 para descartarlos. Solo ACK tras inbox durable
   independiente que sobreviva a la recuperación; de lo contrario respuesta
   reintentable y procedimiento de reentrega/consulta canónica acordado con el
   proveedor. No inventar un ingress productivo a partir del runtime QA.
6. Demostrar el fence con pruebas negativas y observar invariantes/leases y
   marcas de agua; no usar `read_only` de MySQL como prueba universal (usuarios
   privilegiados pueden escribir). Un toggle WordPress tampoco es suficiente.
7. Backup coherente reciente y remoto versionado, integridad y restore aislado
   confirmados; registrar el instante de captura, no el mtime de archivos.

Estas medidas no impiden que el proveedor liquide o entregue eventos de pagos
anteriores. El fence local NO demuestra “cero pagos posteriores”. Si una marca
de agua o un escritor es desconocido, permanecer en reconciliación.

La ventana debe tener duración máxima aprobada, responsable y procedimiento de
extensión; ante interrupción conservar latch. No reabrir escrituras por timeout
ni desbloquear automáticamente un journal ambiguo.

## Incidente y reconciliación

1. Contener escrituras sin destruir colas/leases. Preservar fuente completa,
   backup del estado incidente, journals, inbox/outbox, acciones e identidad
   ejecutada. No borrar volúmenes ni restaurar sobre la fuente.
2. Evaluar rollback de código solo con compatibilidad comprobada. Si es
   desconocida, conservar runtime contenido y reparar hacia adelante.
3. Restaurar snapshot en clon sin egress ni emisores. Contrastar deltas desde
   la captura hasta el fin de la ventana más el horizonte de entregas tardías
   acordado; el reloj local no establece ese horizonte del proveedor.
4. Conciliar individualmente, por identidades durables e idempotentes:
   - pedidos: creados, modificados, cancelados y reservas posteriores;
   - pagos: estado canónico, liquidación, monto, moneda, vendedor, referencia,
     duplicados, rechazos, reembolsos y contracargos; nunca cobrar de nuevo para
     “reponer” un registro perdido;
   - webhooks: recibidos, pendientes, reintentados y ya procesados; preservar
     deduplicación. Una firma original expirada no autoriza replay sin validar;
   - stock: reservas, reducciones, liberaciones, ajustes y devoluciones según
     fuente autoritativa; no sumar movimientos duplicados;
   - proveedor/fulfillment: IDs remotos y envíos ya aceptados; no reenviar pedidos;
   - jobs, mensajes, clientes/consentimientos y otras escrituras: no reemitir
     acciones completadas ni perder obligaciones posteriores al snapshot.
5. Preferir corrección hacia adelante/merge controlado con APIs CRUD y
   auditoría a reemplazo total de DB. Cualquier sustitución productiva necesita
   autorización específica, plan de preservación/replay y comprobación doble.
6. Reabrir por fases solo tras revisión A1/A2, pruebas negativas/positivas,
   reconciliación sin partidas inexplicadas y aprobación. Registrar pendientes
   explícitos, responsables, evidencia y plan de observación de eventos tardíos.

No hay comando de restore productivo automático en esta entrega.

## Pruebas ejecutadas y límites

`test_real_commerce_migrations.py` usa ZIPs públicos fijados por SHA-256:

| Paquete | URL | SHA-256 |
|---|---|---|
| WP 6.9 | https://wordpress.org/wordpress-6.9.zip | `3e95777a3acb3b05d5cdbd31b16fc1e9b71122ebe3c1f18c6f53dee3eab0d111` |
| Woo 11.2.0 | https://downloads.wordpress.org/plugin/woocommerce.11.2.0.zip | `66e91b45b057b64c73d4521111cea5bdc78c4c89de8fa2ca4b18b9422706d722` |
| Woo 11.3.1 | https://downloads.wordpress.org/plugin/woocommerce.11.3.1.zip | `1502600c738840f7f9ebfa2f11e1aaff087221a5fc5a2006c51be2d874ae2a09` |

No se inventó otra identidad de release: el fixture usa el único manifiesto
compuesto de #378. ZIPs y dependencias extraídas quedan fuera de Git.

```sh
BAKATA_REAL_MIGRATIONS=1 \
BAKATA_WP_OLD_ZIP=/ruta/wordpress-6.9.zip \
BAKATA_WOO_OLD_ZIP=/ruta/woocommerce-11.2.0.zip \
BAKATA_WOO_NEW_ZIP=/ruta/woocommerce-11.3.1.zip \
python3 scripts/test_real_commerce_migrations.py RealCommerceMigrations
```

La ejecución inicial aprobada (79.338 s; no RTO operativo) verificó:
WP `60717 → 61833`, Woo `11.2.0 → 11.3.1` con **9 callbacks reales**,
CPT → HPOS con sync/verify, pedidos CRUD conservados. Después del backup:
dos pagos **simulados por CRUD sin gateway**, pedido adicional, refund local
sin API, movimientos de stock, recibo local sintético de webhook y una acción
real de Action Scheduler. Se restauró el dump en una segunda DB: perdió esos
deltas; la fuente los conservó. Resultado: `reconciliation-required`,
`commercial_recovery_verified=false`. No hubo cobros ni webhooks del proveedor.

El caso definitivo volvió a ejecutar sync/verify HPOS después de los deltas:
**1/1 aprobado en 81.847 s**, 9 callbacks, sin pendientes de sync. Log local:
`%TEMP%/opencode/agent3-real-migrations-final.log`. Red interna, sin puertos
publicados; bloqueos HTTP/mail y cron desde MU; recursos nuevos exclusivos
limpiados. Se diagnosticaron fallos de permisos del fixture, requisito mínimo
WP de Woo, semántica eval-file/strict_types y selección del ID sintético antes
de repetir. No se debilitaron controles activos.

## GO/NO-GO de ventana compartida

**NO-GO actual.** Se requiere: Full CI del SHA final, adaptador A1 empaquetado y
validado, compatibilidad del candidato comercial real (incluidos plugins MP y
Dropi), fence probado, backup fresco remoto/restorable, evidencia de pagos/
webhooks sandbox real, catálogo/precios/stock/envíos y textos aprobados por A2,
política de migración por SHA, procedimiento de reconciliación y autorización
específica de una única ventana. Retención, recurrencia, RPO/RTO y alertas no
se consideran garantizados por estas pruebas.

La solicitud conjunta debe adjuntar esos artefactos y responsables, no pedir
un GO genérico sobre una demostración sintética. A1 confirma ejecución y
recuperación; A2 confirma identidad/readmisión y negocio. La aceptación de ambos
está pendiente; comentarios en GitHub solo documentan la coordinación.

# Contrato de activación del runtime de PROD (`bakata-composite-runtime-v1`)

Estado: **propuesto, v1**. Requiere validación conjunta con el Agente 3 antes de
crear el marcador de activación. No modifica el runtime por sí mismo.

## Propiedad

| Área | Responsable |
| --- | --- |
| Runtime comercial de PROD (arranque, contenedores, WordPress, MariaDB) | Agente 3 |
| Adaptador de despliegues, ledger, SSM, OIDC, selección de releases y rollback | Agente 1 (Control) |
| Activación del marcador y ventana coordinada | Ambos, con aprobación del operador |

## Invariantes

1. `/srv/bakata/current` es un symlink root-only y la única fuente de la
   release activa. Apunta a `/srv/bakata/releases/<sha>-<digest>`.
2. La release debe contener `runtime-manifest.json` con
   `schema=bakata-composite-runtime-v1`, `source_commit=<sha>` y la lista de
   archivos con bytes y SHA-256. Cualquier discrepancia o ruta fuera del
   directorio se rechaza.
3. El runtime no puede caer a una ruta fija anterior: si el puntero falta, es
   ambiguo o el manifiesto no verifica, **no arranca** (fail closed), salvo el
   modo de recuperación documentado y explícito.
4. El arranque es ordenado: MariaDB lista (healthcheck/InnoDB) → WordPress →
   upstream → smoke. La parada es inversa.
5. `TEST` queda fuera del contrato.

## Transacción de despliegue (Control)

1. Lock compartido `/run/lock/bakata-candidate-ops.lock` y marcador
   `/var/lib/bakata/production/installation-in-progress`.
2. Respaldo verificado obligatorio: manifiesto completo, checksums, dump con
   esquema, archivo WordPress con `wp-config.php`, antigüedad máxima.
3. Verificación de la release y de su manifiesto.
4. Journal durable: `switching` → `verifying` → `succeeded`/`rolled-back`.
5. Switch atómico del puntero.
6. Reinicio ordenado de la cadena del runtime.
7. **Smoke y verificación de la release realmente ejecutada**, no solo del
   puntero:
   - la fuente de los bind mounts read-only del contenedor WordPress en
     ejecución debe pertenecer a la release objetivo;
   - el `source_commit` del manifiesto montado debe coincidir con el SHA
     solicitado;
   - HTTP privado y consulta read-only a MariaDB deben responder.
8. Ante cualquier fallo: restaurar el puntero anterior, reiniciar la cadena
   anterior, verificar que la release ejecutada volvió a ser la previa y
   registrar `rolled-back`. Si la verificación es ambigua, el journal queda en
   `reconciliation-required` y no se declara éxito.

## Gate de activación

El CLI de Control solo ejecuta el switch si existe el archivo root-only
`/etc/bakata/runtime-consumes-current`. Ese archivo se crea únicamente cuando:

- este contrato está validado por ambos agentes y versionado en `main`;
- el runtime consume realmente el puntero (prueba en sandbox con dos releases
  distinguibles);
- existe respaldo remoto verificado;
- el operador aprueba la ventana.

Hasta entonces el wrapper responde `blocked/runtime-activation-pending` y no
modifica nada. `deploy_enabled` permanece `false`.

## Evidencia de aceptación

- Sandbox con dos releases distinguibles: tras el switch, la release
  ejecutada (mounts y manifiesto) cambia y coincide con el SHA solicitado.
- Fallo de smoke: la release ejecutada vuelve exactamente a la anterior.
- Interrupción simulada: `recover` deja `rolled-back` o
  `reconciliation-required`, nunca `succeeded` ambiguo.
- Ledger append-only con correlation ID, estados cerrados y `verified` solo en
  `succeeded`.

## v2 - Requisitos adicionales aprobados (dirección técnica, sin autorizar ejecución)

1. **Intelligence inactivo durante la ventana.** El Agente 2 confirma que sus
   agentes, temporizadores y colas quedan inactivos antes del switch. Si el
   cambio de identidad comercial (credencial Dropi/rol del lector) lo requiere,
   se documenta la readmisión posterior y no se declara completa sin ella.
2. **Respaldo reciente, íntegro y remoto.** Se exige respaldo local verificado
   (manifiesto, checksums, dump con esquema, WordPress con `wp-config.php`,
   antigüedad máxima) **y** copia remota disponible con la misma integridad
   comprobada. Sin copia remota no hay GO.
3. **Migraciones de base de datos.** Se registra el estado antes y después.
   Una migración NO autoriza restaurar automáticamente el respaldo. Debe
   demostrarse compatibilidad del código previo con el estado nuevo para
   rollback de código; si no, mantener contención y reconciliar. Escrituras
   posteriores al respaldo o historia incierta bloquean la restauración
   productiva. Restaurar primero en clon aislado, preservando la fuente y sus
   transacciones. Ver procedimiento actualizado en
   `commercial-recovery-safety-2026-12-09.md`. Recuperar puntero/runtime no
   acredita recuperación de datos ni recuperación comercial.
4. **`reconciliation-required` es un latch durable.** Se persiste en el journal
   y bloquea toda operación nueva, incluso tras reinicio del host o pérdida del
   proceso que tenía el lock. Solo una reconciliación verificada lo libera.
5. **Smoke ampliado.** Catálogo (lectura visible), carrito (creación y lectura
   sin pago), checkout (render sin envío), administración de Mercado Pago
   (acceso autenticado de solo lectura según contrato) y ausencia de errores
   fatales (log de PHP/WordPress acotado). Ninguna prueba mueve dinero ni crea
   pedidos reales.
6. **Exclusión mutua total.** Un único lock compartido para Control, GitHub
   Actions y procedimientos manuales; el workflow usa `concurrency` por
   ambiente y el CLI comprueba además el marcador duradero. Dos despliegues
   concurrentes deben fallar, no esperar silenciosamente.
7. **Métricas operativas.** Documento con duración estimada de indisponibilidad
   (parada + arranque + smoke), RPO (respaldo verificado más reciente), RTO
   (restauración probada) y procedimiento manual de recuperación paso a paso.

`deploy_enabled=false`, `activation=false` para Intelligence y TEST intacto
hasta la aprobación explícita de la ventana.

## Revisión de seguridad de recuperación — propuesta para Agentes 1 y 2

El único manifiesto de release sigue siendo `runtime-manifest.json`,
`bakata-composite-runtime-v1`. El objeto de infraestructura propuesto tiene
discriminador `bakata-composite-runtime-contract-v1`; no es otro manifiesto de
código ni debe instalarse como identidad de release.

El ejecutor requiere política `no-data-change` o `backward-compatible` antes de
invocar un adaptador de runtime. `unknown` e incompatibilidad bloquean antes
del switch. Esa declaración necesita evidencia de compatibilidad revisada:
no es por sí misma autorización. Recovery de journal antiguo sin política
también bloquea. El ejecutor no restaura bases productivas.

`rolled-back` se limita a `recovery_scope=pointer-only` o `runtime-only` y
`commercial_recovery_verified=false`; no cambia el estado comercial a GO.
La confirmación conjunta de esta revisión y del adaptador concreto sigue
pendiente. Los comentarios de coordinación no equivalen a aceptación de los
otros agentes ni a aprobación del operador.

# INT-18L.7 — Reconciliación de admisión y revisión operativa

## Alcance y procedimiento

Raíz privada única por tienda, 0700, archivos 0600, filesystem local confiable. No copiar o restaurar registros a otra raíz para eludir bloqueos. El registro es una máquina de estados cooperativa, no un control contra root. Mantener respaldo coherente de registro y ledgers fuera del flujo de ejecución; no promover copias automáticamente. No autorizar live.

- idle: claim explícito, respeta cooldown.
- pending: `pending-review --census fixture-nombre`. Si pristine-binding-review, `reconcile-pending --census fixture-nombre` puede completar únicamente la vinculación original. Revalida esquema, archivo privado, token original, censo inicial exacto, dos claves esperadas, cero evidencias, dispositivo/inode durante inspección y CAS de ambas claves del registro. No crea ni modifica el ledger, no consume nuevo slot, no libera, no ejecuta trabajador. Si el CAS ya se confirmó, consultar status (bound); no repetir claim.
- pending sin archivo, esquema incompleto, binding distinto o evidencia: no reparar ni crear otro ledger. Mantener bloqueo. Errores SQLite no reconocidos se propagan; no se clasifican como seguro.
- bound: review. Reserva sin evidencia: detener y conservar; no renovar ni liberar. Evidencia válida: recuperación explícita solo después de comprobar detención del trabajador/proxy; el operador no reconstruye la respuesta. Censo terminal verificado: release explícito respeta cooldown.
- No usar API interna/CLI antiguo para escribir. No autorizar simultáneamente procesos fuera del flujo administrado. No existe garantía contra restauración de snapshots, pérdida del registro o host comprometido.

## Límites actuales (no ampliados)

| Control | Límite de laboratorio |
|---|---|
| Censos registrados por raíz | 100 |
| Censos activos | 1 |
| Ventanas | hasta 2 páginas por autorización; 3 páginas por censo gestionado |
| Filas por página | 10; fixture final 3 |
| Vigencia | hasta 300 s |
| Cooldown | 10 s |
| Trabajador sintético Python | 20 s por invocación |
| Supervisor Docker | hasta 210 s, aparte de preparación y limpieza |
| Historial | 100 rondas, 512 MiB |
| Benchmark | 100k productos sintéticos por ronda; no prueba transporte real |
| HTML | 100 filas por exportación, 10 eventos por producto, 4 MiB |

La recuperación no prueba integridad contra root (antes de bind no hay inode original registrado), ni recuperación de disco, ni disponibilidad bajo caída del host. El registro inicial sin fila GLOBAL no es reparable por este mecanismo. La raíz canónica sigue siendo responsabilidad operativa. Para piloto real continúan pendientes autorización explícita, entrega de credenciales por ejecución, verificación de aislamiento IAM/KMS/red/terminación y condiciones permitidas por proveedor. NO-GO. Cuatro pruebas nuevas, una usa subproceso con salida abrupta real antes del CAS; ejecución CI pendiente.

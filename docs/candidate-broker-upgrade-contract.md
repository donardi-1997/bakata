# Contrato de actualización inerte del broker candidato

Estado: **diseño pendiente de implementación y aceptación**. No es un
instalador, un comando operativo ni una autorización de ejecución. El intento
de actualización remota no se ejecutó por controles de seguridad de la
herramienta. No se debe tratar ese bloqueo como un fallo del servidor ni
como permiso para buscar rutas alternativas.

## Alcance

Solo el runtime del broker de `bakata-prod-2gb`. No se autoriza acceso a
claves privadas, lectura de secretos, escritura de tokens, modificación
de IAM, apertura del socket, activación de Roles Anywhere, reinicio de
WordPress ni cambios de producción original o QA.

## Invariantes y aceptación

| Fase | Evidencia requerida |
|---|---|
| Preflight | Identidad exacta de candidata, Full CI del SHA, hash actual y destino aprobados, socket y servicio inactivos, configuración AWS ausente, exclusión mutua. |
| Preparación | Baseline preservado y verificado, fuente inmutable, registro durable de intención. |
| Actualización | Cambio restringido a runtime revisado, sin modificar unidades, certificados ni credenciales. |
| Verificación | Hash y permisos esperados, importación sin iniciar servicio, pruebas sintéticas de namespace y de aislamiento, comprobación de inactividad. |
| Cierre | Recibo durable ligado a SHA/CI, hashes anterior y nuevo, identidad del destino y resultado de pruebas. No confundir con recibo de activación. |
| Recuperación | Estado incierto bloquea nuevos intentos; preservar baseline y evidencia, verificar estado antes de decidir la recuperación. |

## Casos de prueba obligatorios

1. Host incorrecto, SHA no aprobado, hash inesperado o lock ocupado:
   rechazo sin cambios.
2. Socket activo, servicio activo, configuración de credenciales presente
   o unidades alteradas: rechazo sin cambios.
3. Destino previamente instalado con versión conocida: actualización
   inerte y recibo verificable.
4. Repetición del mismo SHA con recibo válido: resultado idempotente.
5. Interrupciones en preparación, actualización y verificación:
   estados inequívocos o bloqueo para reconciliación; nunca afirmar
   éxito sin verificar el estado observado.
6. Fallo de comprobación posterior: probar recuperación del baseline
   en un entorno desechable, sin iniciar servicios.
7. Ausencia de secreto candidato, etiqueta incorrecta y referencia a
   producción: rechazo; las pruebas de escritura usan clientes simulados.
8. Ningún resultado de este contrato autoriza el cutover ni la apertura
   del socket. La aceptación de Roles Anywhere es una fase separada.

La aceptación deberá cubrir estas pruebas en una implementación versionada,
con Full CI del SHA exacto y evidencia del entorno autorizado. No se han
ejecutado todavía las pruebas transaccionales aquí enumeradas.

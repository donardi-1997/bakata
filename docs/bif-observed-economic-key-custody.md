# Custodia local de clave económica — candidato

La clave HMAC es exclusiva de la importación económica local; no es credencial de Dropi, WordPress, AWS o BBA. El contrato actual verifica HMAC al importar, no al releer resultados ya aceptados; rotar no invalida resultados persistidos ni demuestra autenticidad retrospectiva. No se cambian sus hashes, vigencias o revocaciones.

## Admisión y operaciones

Solo Linux, operador autorizado con acceso Docker (frontera privilegiada), checkout y proyecto revisados. Seleccionar una carpeta privada dedicada fuera del checkout, webroot, backups generales y sincronizaciones. La carpeta debe ser 0700 del UID efectivo; sus ancestros deben estar bajo control del operador, no ser modificables por otros. El archivo debe llamarse economic-return.key, modo 0600, regular, un enlace, mismo UID. No se siguen enlaces simbólicos finales. No registrar ni copiar el contenido. La carpeta debe permanecer estable durante toda la vida de la clave.

Los comandos siguientes son interfaces candidatas, **no instrucciones de activación inmediata**. Requieren aprobación del host/ruta y mecanismo de custodia y recuperación:

```sh
PYTHONPATH=services/intelligence python3 -m intelligence.observed_cost_key initialize --key-file /RUTA_PRIVADA/economic-return.key --apply
PYTHONPATH=services/intelligence python3 -m intelligence.observed_cost_executor --key-file /RUTA_PRIVADA/economic-return.key --identity ID_HEX --revision REV_HEX --wp-user ID --mode unit --apply
PYTHONPATH=services/intelligence python3 -m intelligence.observed_cost_key rotate --key-file /RUTA_PRIVADA/economic-return.key --apply
```

Inicialización exige ausencia del archivo; genera 32 bytes aleatorios sin imprimirlos. Rotación valida el anterior y sustituye atómicamente, con fsync de archivo/directorio. Bloqueo compartido de carpeta durante el ejecutor y exclusivo durante rotación, sin esperar ni reintentar. Un error de I/O después de publicar deja estado incierto: inspeccionar privadamente, no repetir a ciegas. No usar --key-file junto con BAKATA_COST_RETURN_KEY_HEX. El antiguo modo ambiente permanece por compatibilidad CI; **no usarlo en la operación real file-backed**; no participa del lock. La clave viaja solo al proceso CLI de importación según contrato existente (visible para operador Docker privilegiado). No se añade a WordPress activo, Git, argv ni logs. El lock no protege contra actores privilegiados o escritores que no cooperen.

Antes de rotar: suspender ejecuciones, reconciliar timeouts/importaciones inciertas, confirmar que no quedan procesos CLI anteriores y que no se usa el modo ambiente. La rotación no ofrece gracia ni reintento de firmas previas; nunca importar paquetes antiguos. La clave anterior no se archiva automáticamente. Definir recuperación privada aprobada y política de revocación antes de admisión. Si se pierde, no inventar una clave histórica: revisar operaciones inciertas y aprovisionar una nueva bajo autorización. Los resultados existentes conservan su historial. El ensayo local no instala ni usa secretos reales.

Pendientes: Full CI, restauración #295, validación de host/ACL/identidad, admisión del mecanismo de custodia, prueba de importación real con clave nueva y revisión de incidentes. No activar automáticamente.

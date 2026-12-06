# Supervisor independiente del piloto live (BIF-209)

Candidato interno `research_live_supervisor`: observa proxy y DB por ID
completo, imagen fijada y labels de run/rol/expiración. Usa límites de reloj
de pared y monotónico, sin retries de captura. El controlador debe ser
un hijo en sesión propia. La salida cero solo afirma que el coordinador
terminó y el inventario posterior no contiene contenedores del piloto;
no certifica el catálogo, la cobertura ni la limpieza de datos.

Ante fin, fallo, expiración o excepción se intenta, en orden: eliminar
el proxy para cerrar la ruta de salida aprobada, terminar el coordinador,
reconciliar workers dinámicos, eliminar la DB del piloto y confirmar
ausencia. Un fallo no omite los demás pasos. Se inspeccionan IDs completos
antes de eliminar; workers requieren imagen, run, rol, expiración, nombre
derivado del intento y namespace de red de la DB fijada. No se elimina
un contenedor con identidad discordante. No usar prune ni nombres sueltos.
El ledger y el archivo histórico permanecen intactos, incluidos intentos
inciertos. No reactivar ni recrear el proxy o ledger de un run fallido.

## Pendiente de habilitación real

- Integrar con un servicio externo independiente (p. ej. systemd y cgroup
  exclusivo), con el supervisor como padre del controlador, manejo de
  señales y recuperación tras SIGKILL, reinicio del host o pérdida de Docker.
  El finally de Python no cubre estos casos. Evitar creación tardía tras
  matar al cliente Docker; comprobar ausencia y reconciliar tras recuperación.
- Vincular arranque, runtime y autorización a la misma identidad inmutable.
  El supervisor aún no es un requisito de admisión del launcher.
- Revisar almacenamiento temporal de DB, certificados y contraseña. Este
  módulo no elimina volúmenes ni archivos; verificar destrucción separada,
  sin tocar ledger, archive, volúmenes comerciales ni secretos de producción.
- Auditar egress, DNS, rutas, firewall y prueba de caída real con Docker
  sintético; los tests actuales usan dobles sin Docker ni proveedor.
- No ejecutar live, habilitar timer, provisionar AWS ni cambiar QA con
  este PR. CI reutiliza Research credentials and egress validation y
  permite ramas base live apiladas con filtros específicos.

Estado: candidato offline, NO-GO operativo hasta cerrar estos gates.

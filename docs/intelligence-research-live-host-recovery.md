# BIF-209 — Recuperación del host del piloto live

Candidato offline, no habilitado. La unidad
`infra/research-worker/systemd/bakata-live-pilot-recovery.service`
es oneshot de recuperación al arranque, no un launcher ni timer de
captura. Docker debe estar disponible. No reinicia el piloto. No instalar
en producción antes de revisión y rehearsal con datos sintéticos.

## Contrato persistente

La ruta fija /var/lib/bakata-research/live-pilot es root:root 0700.
El directorio runs y el directorio de cada run son root:root 0700.
El controlador futuro debe tomar lifecycle.lock en exclusiva y retenerlo
hasta el fin de su trabajo. Antes de arrancar el proxy, DB y workers
debe publicar el binding exacto de sus IDs precreados con persist_binding:
current.json, root:root 0600, creación exclusiva, fsync de archivo y
directorio. Un manifiesto parcial o existente bloquea el arranque.
No reemplazarlo, borrarlo o recrear ledger para reintentar. El binding
solo contiene identificadores y rutas, no credenciales. La función de
publicación no está todavía cableada al provisioner ni al launcher.

El ledger y la evidencia deben persistir tras reinicio del host. No
ubicarlos bajo /run. Solo se aceptan rutas del run y PKI pki-*/client.

## Recuperación

La CLI sin argumentos obtiene el mismo lock, verifica el manifiesto y
reconcilia contenedores por ID, imagen y etiquetas con DockerRuntime.
Primero corta el proxy, después workers y DB. Confirma ausencia antes
de retirar certificados y contraseña local de DB por rutas, propietarios,
modos y enlaces exactos. Nunca sigue symlinks ni hace borrado recursivo.
No toca ledger, archive ni archivos desconocidos. Una discrepancia se
reporta como recuperación incierta. Mantiene el manifiesto como evidencia.

La unidad está preparada para habilitación explícita al arranque; también
puede invocarse manualmente después de detener el cgroup piloto, no
durante una captura. Para un futuro servicio de captura integrar
ExecStopPost con el módulo de recuperación y KillMode=control-group,
Restart=no, límite de ejecución y dependencia de la recuperación al boot.
No se incluye aún un servicio de captura ficticio ni se da por integrado.
El código debe instalarse desde una revisión fijada, root-owned,
en /opt/bakata/research, sin modificaciones por usuarios no privilegiados.
El acceso al socket Docker sigue siendo privilegiado; las restricciones
de systemd no son una frontera frente a un daemon comprometido.

## Gates pendientes (NO-GO)

- Probar systemd real, SIGKILL, reboot, caída del daemon y creación tardía
  de contenedor; no certificar ausencia durable ante operaciones pendientes.
  El manifiesto debe publicarse antes de start; la creación previa a la
  publicación requiere reconciliación específica del provisioner.
- Integrar lock, publicación y supervisor con servicio de captura real.
- Asegurar DB desechable sin persistencia de token: tmpfs auditado o
  volumen dedicado con identidad y destrucción verificadas. La recuperación
  actual no elimina volúmenes, redes ni datos de DB fuera del contenedor.
  La eliminación de archivos no garantiza borrado físico de discos o backups.
- Validar permisos y montaje real de PKI y ledger, rutas de red y firewall.
- CI y pruebas con dobles de Docker no son evidencia de producción; la
  prueba de propiedad root del manifiesto requiere ejecución root aislada.

No se activan servicios, timers ni consultas al proveedor en este cambio.

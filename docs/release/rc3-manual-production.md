# RC3: entrega manual excepcional autorizada por propietario

Destino único: producción Lightsail, no QA ni Dev. El adaptador `scripts/deploy-production-rc3.sh` se limita a la transición 55c594b04dd49c9a6f3fbc82726e89760517bc65 → 9772c8d1ef4d5be313ac887be57f7709c32dae4f (PR #181). Foundation run 47587543660 y BQI 47587543665 exitosos en el SHA merge; Full CI 47585607711 sobre head del PR. La aprobación explícita del propietario habilita una entrega manual, no CD automático ni apertura de pagos sandbox. No reutiliza Dev ni altera IAM, DNS, secretos, BPR offline o QA.

Preflight real por SSM confirmó host, HTTP 200, DB healthy, 0 archivos rastreados modificados, seis entradas no rastreadas fuera de los mounts sin colisión, 18 cambios first-party, lint offline exitoso y respaldo del día con hashes/gzip/tar válidos. Compose añade solo healthcheck WordPress. El backup previo no es evidencia de restore integral real. El adaptador exige lock compartido, crea respaldo local nuevo bajo pausa de WordPress, verifica hashes, cambia el checkout por fast-forward y comprueba la tienda. Ante fallo intenta rollback de código, no DB. Conserva marcador persistente y backup si la recuperación es ambigua; no reintentar. Preserva archivos no rastreados. El nuevo backup no sustituye S3/backup integral ni prueba restaurabilidad. La salida de smoke no acredita pagos live E2E, y el runtime QA de Mercado Pago debe seguir inactivo en producción. Los cambios pueden interrumpir brevemente WordPress; DB no se recrea.

## Bloqueo durable tras rollback ambiguo

Un `flock` se libera cuando el proceso termina; dejar `state/in-progress` no
retiene por sí solo ese lock. En una conciliación futura, los consumidores del
lock compartido deben bloquearse si existe cualquier entrada en
`/var/lib/bakata-production-release/in-progress`: `backup-dev.sh`,
`consistent-compose-snapshot.sh`, `dropify-dev-preflight.py` y este adaptador
RC3. El adaptador fuerza a disco el directorio de estado, el archivo y su
entrada antes de detener WordPress; un error de `fsync` aborta antes del cambio
destructivo. Solo el adaptador puede renombrarlo a un estado terminal tras smoke
verificado de rollback o éxito; los fallos ambiguos lo conservan. No se
considera resuelto por HTTP 200. Las copias root-owned instaladas en
`/usr/local/sbin` son externas al checkout Git; antes de dar por efectiva esta
protección, el operador debe actualizarlas de forma coordinada y verificar sus
hashes. Los fixtures sintéticos de GitHub Actions siguen tomando un lock aislado
del host efímero; sus variables no cambian el lock ni omiten la exclusión mutua.
CI prepara el archivo canónico solo en su runner descartable. El ensayo de
restore falla cerrado en Windows/MSYS/Cygwin porque la privacidad efectiva de
ACL temporales y `flock` no está verificada; ejecútalo solo en Linux o en CI.
Este cambio de código no realizó esa instalación ni consultó producción.

Usar primero `--preflight`, y solo con aprobación del propietario y código del adapter verificado `--execute`, en el host fijado. No ejecutar desde una rama mutable o como script descargado sin verificar. No extender a otros commits sin revisar evidencia, esquema y compatibilidad. BPR genérico sigue bloqueado hasta completar su adaptador y cadena de release.

## Dropi credential overlay procedure

The historical RC3 adapter is a one-time, commit-pinned release and is not the
ongoing Dropi deploy path. Use
`scripts/deploy-production-dropi-overlay.sh preflight` followed by `apply` for
the one-time production mount, and install its reviewed, root-owned copy at
`/usr/local/sbin/bakata-deploy-dropi-overlay` for future WordPress recreation.
Every apply uses the production base Compose file plus
`infra/research-worker/compose.credential-broker.yaml`, project `bakata`, and
`--no-deps` with only the WordPress service. The script takes the shared
production lock and marker, records container/image/volume IDs and config
hashes without database contents, verifies the database container ID remains
unchanged, and automatically recreates only WordPress from base Compose if its
health checks fail. `rollback` restores the base WordPress configuration and
leaves the broker UI fail-closed. Never use on QA/CI, restart MariaDB, rename
volumes or remove the overlay during a code rollback. Verify the installed
script's SHA-256 after each reviewed update.

## Incidente y recuperación de la primera transición

SSM 6e8ff649-e0ea-4a63-b93e-41810327d36e: backup nuevo íntegro, fast-forward y rollback de Git ejecutados, smoke incompleto. Causa comprobada: umask 077 heredado por Git dejó PHP y CSS/JS afectados con modo 600, ilegibles por UID 33. El contenedor volvió a arrancar con HTTP 200 pero Bakatá Core no podía cargar; su opción de activación seguía intacta. Se restauraron exclusivamente los modos Git de nueve archivos rastreados, sin cambiar contenidos, permisos de secretos ni DB. SSM dd1af05a-6dc7-4d68-82f3-a57b8ad3acf1: READABILITY, WP/Woo/Core/theme, identidad, DB y HTTP PASS; marker reconciliado. Se preservó el respaldo y tres fuentes locales. La nueva revisión separa umask Git 022 de backup 077, añade comprobación de legibilidad UID 33 antes de arranque y diagnóstico de smoke por etapa. No presentar el primer intento como deploy exitoso.

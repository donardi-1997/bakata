# Launcher local del piloto (BIF-209)

Candidato interno DockerPageLauncher, sin CLI de activación. Recibe
RuntimeBinding fijado por revisión: IDs completos de DB, proxy, redes,
imágenes, run y expiración; referencia de auditoría de egress. Comprueba
raíz privada, permisos y montajes, topología y miembros exactos, redes
privada internal y egress separadas, proxy rootfs read-only y sin caps,
identidad y ausencia de puertos publicados. La referencia de auditoría
no valida por sí sola firewall, rutas del host o seguridad de DNS. No
usar sin verificación independiente, watchdog activo y DB desechable
auditada (sin logs/backup de token).

Invocación mediante callback delivery(ledger,binding,client,launcher).
Reserva SQLite antes de create, contenedor único por intento con imagen
exacta, red compartida únicamente con DB independiente, UID33,
rootfs read-only, montajes RO, cap-drop ALL, recursos limitados, sin
TTY ni logging Docker. Envía frame por stdin, captura stdout acotado
<=262144 bytes y deadline monotónico; al finalizar elimina el contenedor
por ID validado y comprueba ausencia. Ante create, timeout, attach o
cleanup incierto retiene la reserva. No repetir ni recrear ledger.
El supervisor externo debe limpiar por identidad verificada si el
controlador muere (aún no integrado en deployment live).
Tests de construcción/scope offline; no ejecución del launcher live.
Falta provisionar y auditar red, bind real y supervisor; aún no hay
credencial real ni consultas al proveedor. No tocar QA ni storefront.

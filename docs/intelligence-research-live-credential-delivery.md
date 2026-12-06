# Habilitación de credencial del lector (BIF-209)

El propietario comunica permiso de reutilización de la implementación
WooCommerce; no se crea una API nueva. Antes de transferir la credencial
confirmar cuenta/tienda, alcance de reutilización del token y riesgo si
el proveedor no permite un token dedicado. Operador crea el secreto por
canal privado de Secrets Manager (us-east-1), nombre
`bakata/research/dropify/pilot`, formato existente
`bakata-dropify-research-secret-v1` con store_id y token. No enviar
el valor por chat, Git, argumentos de CLI o logs. Fijar ARN, VersionId,
cuenta y tienda; la referencia SHA-256 de esos metadatos (no del token)
vincula el source_ref del plan. Leer solo la versión AWSCURRENT aprobada,
con cliente regional sin retries ni debug, tras reserva de página.

`research_live_credential_delivery.delivery` verifica reserva y binding,
lee con load_pinned, revalida vigencia y envía frame canónico acotado
por stdin privado al launcher revisado. `live-catalog-page.php` comprueba
el source_ref autoritativo en SQLite antes de leer stdin; verifica el
frame exacto y provisiona una fila en DB research local dedicada,
solo en página 1. Páginas siguientes exigen idéntica credencial;
no sobrescribe o migra tokens. Gate verifica nuevamente reserva antes
de HTTP. No cambia el conector comercial. Los callbacks son internos,
no una frontera contra el controlador privilegiado.

El launcher sigue pendiente; debe usar stdin sin TTY, sin persistir el
frame o registrar argumentos/dumps, imágenes y montajes exactos, límite
de ejecución y egress independiente. La base de investigación es
desechable, aislada y sin backups, logs SQL general/slow/audit/binlog
de secretos; verificar limpieza, no prometer borrado físico de disco.
Sin copiar base de datos comercial. AWS IAM y secreto reales no creados
o consultados; el rol de credencial existente es una plantilla ECS
inactiva, aún no acredita permisos del futuro launcher. Tests sintéticos
de binding, reserva, caducidad, error redactado y tabla aislada. Sin
proveedor ni despliegue. El smoke anterior 3132dd4 pasó, no se transfiere
su resultado a esta revisión.

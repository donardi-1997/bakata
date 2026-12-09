# BCO-11 — separar checkout y runtime de WordPress

## Hallazgo y alcance

La configuración base de compose.yaml monta el tema bakata y bakata-core
desde rutas relativas al checkout, tanto para WordPress como CLI. El antiguo
adapter RC3 mueve ese checkout. Un fast-forward posterior puede cambiar
los archivos visibles aunque los mounts sean read-only desde el contenedor.
El marcador de éxito histórico no prueba los bytes activos. OpenCode informó
checkout ee6bccce y marcador 17e136e8; este PR no reconsulta el host.

La corrección permanente es desplegar código desde el artefacto BPR
verificado, en directorios separados por commit y digest, y fijar mounts a
la ruta concreta de la release. Un puntero de estado no debe ser el source
de un bind mount: cambiar un symlink no garantiza que un contenedor
existente cambie sus mounts. Un adapter deberá recrear el servicio y
comprobar los mounts efectivos. La copia de datos persistentes, DB y
configuración permanece separada.

## Bloque entregado

scripts/bakata_release_mounts.py materializa bytes previamente verificados
en scratch privado POSIX, usa publicación por rename, fsync y permisos
0444/0555, verifica set, tipos, propietario, hardlinks, permisos y bytes.
Reutilizar la misma release requiere verificación de nuevo. Genera
fragmento Compose JSON con sources absolutos concretos para las dos rutas
de código existentes de wordpress y cli, read_only y create_host_path=false.
El plugin agent-dashboard se incluye en BPR pero no se monta ni activa
automáticamente. El recibo es de staging, nunca de instalación o autorización.
La prueba cambia realmente el checkout Git y conserva ambas releases.

No se modifica compose.yaml ni overlays activos, no se ejecuta Docker, no
se crea un directorio permanente en producción y no se cambia el marcador.
El scratch 0700 es de ensayo, no un directorio de runtime. Para el adaptador
real elegir root controlado por root, con permisos de traversing/read
mínimos para el UID del servicio; comprobar con el contenedor real.
Los modos no impiden cambios de root: revalidación y mínimo privilegio
son necesarios. No se pretende demostrar una transacción real con este PR.

## Migración operativa pendiente (NO-GO hasta evidencia)

1. Confirmar identidad de destino y mounts actuales de todos los servicios,
   incluidos overlays opcionales y jobs CLI; inventariar archivos activos,
   plugins, configuración y fuentes locales. No asumir que HEAD o
   last-success acredita la instalación.
2. Reconciliar baseline con bytes observados. Preservar fuentes locales
   ignoradas (RC3 documenta tres fonts); no copiar overlays arbitrarios
   ni incluirlos silenciosamente en el digest BPR. Registrar y validar un
   contrato explícito de assets auxiliares, o bloquear.
   En la candidata se comprobó que un bind de un archivo auxiliar dentro
   del tema ya montado read-only falla al crear el contenedor (`docker:125`,
   `read-only file system`). Mantener el artefacto BPR original sin cambios:
   construir otra release **compuesta** con los bytes BPR verificados y
   los tres assets bajo manifest separado, más un digest canónico del
   conjunto. Montar solo el tema y Core de esa release compuesta con sources
   concretos; verificar ambos digests, permisos, mounts y bytes. Nunca
   omitir los fonts ni hacer writable el tema para sortear el error.
3. Preparar release candidata autenticada y baseline recuperable,
   backup consistente de datos/configuración y restore probado.
   Ensayar aislamiento de red, permisos, Compose merge efectivo,
   compatibilidad PHP, WordPress, WooCommerce y MariaDB.
4. Bajo lock compartido con mecanismos anteriores y journal durable,
   fijar proyecto, env file, servicios, imágenes, volúmenes persistentes,
   puertos y overlays. Deshabilitar rutas antiguas de mutación mediante
   transición revisada; no cambiar permisos para aparentar cumplimiento.
5. Con autorización específica del propietario, aplicar override de
   rutas concretas mediante recreación del servicio WordPress sin recrear
   DB ni volúmenes; el CLI futuro debe usar el mismo override. Verificar
   runtime mounts, UID/readability, código y smoke. No usar git pull.
6. Registrar recibo durable solo tras verificación efectiva, incluyendo
   digest de configuración y mounts, SHA del artefacto, backup, resultado
   smoke y versión anterior. Ante error, restaurar override anterior,
   recrear WordPress y verificar. Migraciones de datos requieren su
   propio contrato; no asumir que rollback de código revierte datos.
7. Si no se conoce estado final, conservar lease y evidencias para
   reconciliación; no reintentar a ciegas. No borrar releases anteriores
   hasta política aprobada y prueba de recuperación.

QA tiene configuración/guardas propias; el fragmento base no es una
autorización para reemplazarlas ni para activar QA. Dev sigue futuro.

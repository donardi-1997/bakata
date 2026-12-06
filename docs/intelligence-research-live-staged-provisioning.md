# BIF-209 — Aprovisionamiento automático por etapas

Candidato sintético, create-only. No instala servicios ni provisiona AWS.
No ejecuta la consulta de catálogo. No activa el proxy real ni recibe
credenciales Dropi. Se usa el código y las imágenes exactas del smoke
existente en runner GitHub-hosted desechable.

## Secuencia automatizada

1. Generar run sintético único, directorio privado, lock exclusivo, ledger
   y PKI efímera. Generar contraseña local de DB, sin token de proveedor.
2. Registrar intención inmutable, fsync antes de crear recursos.
3. Crear dos redes bridge internal (también la candidata a egress).
4. Crear DB detenida con almacenamiento tmpfs, password por archivo,
   sin volúmenes persistentes, sin puertos y sin restart.
5. Crear proxy detenido, sin flag live, read-only, sin capabilities,
   con PKI privada y ledger de solo lectura. Grupo suplementario 33
   permite leer ledger root:33 0640 sin cambiar UID principal del proxy.
6. Conectar y verificar configuración de redes e identidad de imágenes;
   publicar binding exacto en current.json antes de cualquier start.
7. Releer binding, verificar estado created, reconciliar contenedores,
   comprobar ausencia, eliminar redes por ID/labels y retirar archivos
   privados. Preservar ledger, intención y manifiesto durante el ensayo.

El hash de intención sintética no es una auditoría de egress. El launcher
live debe rechazar este binding porque ambas redes son internal y el
proxy está detenido. No reutilizar la intención ni las identidades para
una autorización real. El runner desechable elimina sus datos sintéticos
al final; no confundir con la retención de evidencia en un host real.

## Validaciones

Seis pruebas unitarias cubren construcción, rechazo de scope real, redes
externas, volúmenes persistentes, activación del proxy, rollback y
publicación. La prueba real Docker se añade al shard live-reader de
Dropify catalog validation: reutiliza las imágenes ya construidas y
MariaDB ya descargada. No elimina pruebas anteriores ni debilita el
check agregado. El workflow se habilita para el PR apilado específico.

## Pendiente / NO-GO

- CI exacto y compatibilidad real de Docker create/network connect con
  contenedores detenidos y tmpfs. Esta etapa no prueba MariaDB sobre
  tmpfs en ejecución ni arranque del runtime completo.
- Integrar arranque supervisado, bootstrap/doctor de DB desechable,
  servicio systemd de captura y recuperación de creación tardía.
- Ante create incierto antes del manifiesto, solo se limpian IDs
  confirmados; conservar intención y bloquear replay. Falta reconciliar
  recursos huérfanos de esa ventana después de crash; no asumir limpieza
  exitosa del host a partir del rollback de IDs conocidos.
- La limpieza de redes está implementada en la ruta de teardown staged,
  no en la recuperación de host del servicio systemd. No se elimina
  almacenamiento comercial ni se afirma borrado físico de disco.
- Auditar firewall, DNS y egress real. La red internal de este ensayo
  no acredita aislamiento del host de producción.
- Vincular credencial autorizada y ejecutar piloto acotado solo después
  de cerrar los gates anteriores.

No hay cambios en producción, QA, AWS ni proveedor.


## Arranque sintético y doctor (extensión del PR #217)

Una vez publicada la identidad exacta y comprobadas ambas redes internal,
el ensayo arranca exclusivamente la DB tmpfs. Espera healthcheck de MariaDB
con plazo monotónico y de pared, crea dos workers efímeros por ID e imagen
fijados y verifica sus argumentos, montajes, namespace y configuración
antes de iniciar bootstrap y doctor. El proxy permanece created, sin
escuchar; no hay reserva de página ni token. Se exige el marcador exacto
LIVE_CANDIDATE_BOOT_PASS y salida cero. Los workers se eliminan por ID
verificado y el finally del ensayo reconcilia contenedores, redes y
archivos temporales. Se conservan los registros durante la comprobación.

El ensayo hosted amplía el presupuesto sintético del run a 300 s, con
límite de 180 s para el arranque y límites por operación. Seis pruebas
adicionales comprueban modos, identidad, almacenamiento, red, manifiesto
y expiración. No es el supervisor de producción: SIGKILL, creación tardía
y reinicio del host aún requieren integración con el servicio systemd.
La nueva ejecución CI debe aprobar antes de considerar verificado el
arranque tmpfs. La aprobación anterior solo corresponde al head anterior
y al ensayo create-only.


## Recuperación de recursos antes de publicar el manifiesto

La intención v2 incluye la ruta exacta de PKI y el hash vincula el binding.
Al recuperar, bajo el lock y después de detener al creador, el inventario
filtrado por run se comprueba por IDs completos, roles únicos, nombres,
etiquetas, imágenes y configuración. Sin current.json solo se aceptan
DB/proxy detenidos en created y redes internal; nunca un worker inesperado.
La recuperación elimina primero contenedores, luego redes por ID y
finalmente archivos privados conocidos tras verificar ausencia. Conserva
ledger e intención. Con manifiesto válido, verifica su coincidencia con
la intención y utiliza teardown por IDs; las redes ausentes se aceptan
solo tras inventario exitoso. No sustituye documentos v1 ni manifiestos
parciales: quedan bloqueados para revisión manual.

La unidad systemd de recuperación se ejecutaría al existir cualquiera
de los dos documentos. No se instala ni habilita aquí.
El ensayo Docker hosted inyecta una BaseException justo antes de publicar
el binding, evitando el rollback normal, y luego comprueba recuperación
y repetición de limpieza. No equivale a SIGKILL ni reinicio real.
Una observación de ausencia no excluye una creación tardía posterior:
mantener NO-GO hasta verificar cgroup, daemon quiescente, reboot real,
servicio de captura y auditoría de egress en entorno autorizado.


## Servicio sintético de ejecución única

La unidad manual bakata-staged-pilot.service usa un controlador fijo,
sin argumentos ni timer. Requiere recuperación y Docker, tiene plazo
de arranque 360 s, KillMode=control-group, SIGKILL de respaldo, Restart=no
y ExecStopPost de recuperación con límite de 180 s. No tiene sección
Install ni se habilita automáticamente. Solo usa sockets AF_UNIX.
El operador debe preparar, tras revisión, /etc/bakata/research (0700),
staged-images.json (0600 root:root, schema bakata-synthetic-images-v1 y
tres IDs sha256 distintos), el código fijado en /opt/bakata/research
y el directorio de estado root-only. No se instala nada en este PR.

El controlador toma lock exclusivo y publica staged-claim antes de
preparar PKI/ledger/contraseña. No sustituye ningún registro. Una segunda
ejecución falla incluso si la limpieza fue exitosa. La recuperación
rechaza una claim incompleta sin intent/manifest: requiere reconciliación
manual de archivos pre-intent; no inventa IDs ni elimina rutas desconocidas.
No autorizar ejecución live a partir de esta aprobación sintética.

CI reutiliza las imágenes del smoke para ejecutar el controlador real
directamente, con directorio desechable, boot/doctor, limpieza, recuperación
repetida y denegación de replay. El ensayo de interrupción ahora mata con
SIGKILL un proceso hijo que ha creado los recursos pero no publicado el
binding, y comprueba la señal antes de reconciliar. No es un reboot ni
SIGKILL del daemon: las operaciones Docker ya finalizaron al inyectar el
fallo. Las pruebas de contrato no ejecutan la unidad systemd instalada;
validar ExecStopPost, cgroup y timeout real en host revisado antes de
cualquier activación. El supervisor del piloto live aún debe integrarse
con la ruta de captura real, que permanece deshabilitada.


## Ensayo de aislamiento de dos redes

El laboratorio TLS de CI deja de tener el upstream en loopback del proxy.
Crea dos bridges internal con subredes explícitas distintas, un origen
HTTPS sintético solo en egress, el proxy en ambas redes y un cliente PHP
de la imagen WordPress fijada solo en private. El proxy escucha 8443
exclusivamente en su IP privada, nunca en la interfaz de egress.
El DNS del laboratorio usa alias Docker y no tiene resolvedor externo
(configuración --dns 127.0.0.1). El nombre real del proveedor se asigna
a loopback del cliente; el dial del proxy se sustituye por el origen
sintético, sin resolución ni conexión al proveedor.

Comprobaciones: membresía exacta de redes e imagen, sin puertos publicados,
ausencia de rutas por defecto IPv4/IPv6, DNS privado positivo y DNS
cross-network negativo, TCP directo a IP del origen denegado, listener
del proxy inaccesible desde egress, mTLS sin certificado denegado, HTTPS
anidado autorizado y segundo túnel rechazado. No se cambia el firewall
del host, no se hacen sondas de servicios comerciales ni de IMDS real.
Los dos bridges son internal: esto no certifica una red egress externa,
la política del firewall de producción, el aislamiento real del namespace
compartido con MariaDB ni el servicio systemd instalado. El cliente PHP
del laboratorio no ejecuta ProductsModel completo. Sigue NO-GO live
hasta una auditoría del host y un ensayo de transporte de extremo a extremo.


## Captura sintética integral de ProductsModel

El nuevo ensayo hosted utiliza la misma imagen WordPress/Dropify ya
construida, otra DB tmpfs y otro ledger independiente. Después del ensayo
TLS se retira el cliente y el proxy anteriores y se crea un proxy nuevo
para el run fijo pilot-ci-capture. El origen HTTPS permanece únicamente en
la segunda red interna. No se solicita DNS público: el host del proveedor
se mapea a un sentinel de validación sin ruta externa (corregido abajo). La CA del origen
sintético se monta solo para esta ejecución sobre el bundle WP; no se
incorpora a la imagen ni a la ruta live. Verificación TLS permanece activa.

Se ejecuta bootstrap/doctor, después el comando real page, con el frame
stdin producido por delivery y un cliente de secretos sintético que exige
ARN/versión/stage exactos y una sola lectura. El ledger reserva antes de
entregar el canario. El test valida los mounts extra de laboratorio antes
de reutilizar verify_created_worker; no llama a preflight live ni modifica
la política de producción. El origen verifica POST, cabecera canario y
cuerpo exacto del conector, devuelve tres productos ficticios. Se exige
proyección de IDs, precio, stock y archivo BridgeArchive, ausencia de
campos privados, parada por página parcial y rechazo de replay. Cleanup
por identidad y evidencia del ledger en directorio desechable.

Pendiente CI exacto: pueden aparecer incompatibilidades reales del hook
http_api_curl, validación de URL de WordPress, mounts o CA. El ensayo no
es autorización real, no prueba paginación múltiple ni acceso a Secrets
Manager, no publica candidatos al catálogo comercial y no prueba la red
de producción. El launcher live conserva su propia preflight sin cambios.

## Corrección del ensayo de captura y secuencia multipágina

El run 47676246939 falló en la entrega de página, después de superar bootstrap,
recuperación SIGKILL y TLS de dos redes. El mensaje público era deliberadamente
genérico y no permite identificar con certeza la excepción interna. Se añade
IPC privado explícito, ejecución attach con stdin y diagnóstico por fase solo
en el laboratorio. No se imprimen stderr bruto, argumentos ni secretos. La
política live y su tratamiento de excepciones permanecen intactos.

El origen sintético exige offsets 0, 10, 20 en orden, devuelve 10, 10 y 3 filas,
y registra solamente marcadores de offset aceptado. El coordinador exige tres
lecturas del cliente sintético de secretos, tres páginas archivadas, 23 IDs
únicos, estado terminal y rechazo del replay de la captura. Se comprueba la
reingesta idempotente de los bytes guardados y sus hashes sin otra solicitud.

Esta corrección sigue pendiente de CI exacto; no equivale a una causa raíz
confirmada ni habilita el piloto real.


## Corrección de compatibilidad WP-CLI eval-file

El run 47677284792 llegó al attach tras superar la inspección y leer
una credencial sintética; registró php_fatal=True y cero POST aceptados.
Se reprodujo localmente el error de compilación de PHP al evaluar
`'?>'. $source` cuando source declara strict_types. La implementación
live-catalog-page.php conserva strict_types y se carga mediante require
desde el nuevo live-catalog-entry.php, compatible con eval-file.
El Dockerfile y el generador de contexto incluyen ambos archivos.

Pruebas: regresión offline de compilación y denegación de argumentos
inválidos; ensayo real WP-CLI con ledger ready, antes de reserva, proxy
o entrega del secreto, que debe denegar limpiamente sin fatal.
Se añaden categorías cerradas de diagnóstico sintético, sin mostrar
stderr bruto. El fallo exacto del run anterior no fue registrado,
así que la hipótesis de causa raíz requiere confirmación en CI.
No cambia la aprobación, el límite de tres páginas ni la política
de transporte/credenciales live. No hay activación real.


## Corrección de validación SSRF de WordPress

El run 47678101367 confirmó WP-CLI sin fatal y denegación limpia de
reserva ausente. La primera captura llegó al conector pero no al origen.
El host sintético anterior 192.0.2.1 pertenece a TEST-NET-1, expresamente
rechazado por wp_http_validate_url. Se cambia únicamente el mapeo
/etc/hosts del laboratorio a 8.8.8.8, el mismo sentinel de política
que ya emplea el proxy sintético. No es un destino de conexión: el
namespace compartido DB/worker debe tener exactamente la ruta conectada
10.250.217.0/24, ningún gateway IPv4 ni default IPv6 utilizable;
el proxy sigue usando un dial sintético fijo al origen privado.

Antes de reservar, un WP-CLI real verifica resolución exacta del sentinel,
aceptación de la URL por wp_http_validate_url, rechazo de TEST-NET-1,
resolución privada del proxy y denegación HTTP con gate desarmado.
No se modifica el filtro SSRF ni TLS, ni se añade DNS externo al worker.
Se registra únicamente un par de bits admission/proxy al abortar
después de instalar el proxy, sin mensajes WP_Error ni credenciales.
La causa del rechazo por rango está respaldada por el código público
de WordPress; el resultado integral requiere CI del nuevo head.


## Evidence and consolidated release candidate (2026-12-06)

Reviewed exact integration head: `2f4362fe2e269f7565014454610cd22798559254`.
Main at retarget: `267f0f12c08f71fefc1bfdb20d5378f76da31efd`.
The stack #212 -> #214 -> #215 -> #216 -> #217 was 90 commits ahead,
zero behind, 60 changed files. PR #217 is the consolidated review against
main; retain the four earlier drafts and their history until consolidation
is accepted. No separate partial merges are needed.

Verified completed runs at the reviewed head:
- [Research credentials and egress validation](https://github.com/donardi-1997/bakata/actions/runs/47679285329): success.
- [Dropify catalog validation](https://github.com/donardi-1997/bakata/actions/runs/47679285274): 11/11 jobs success.
- [Live-reader job](https://github.com/donardi-1997/bakata/actions/runs/47679285274/job/146177930302):
  actual bootstrap/doctor, pre-manifest SIGKILL recovery, dual internal
  networks, mTLS, controlled missing-reservation denial, real WordPress
  URL validation, original hardened ProductsModel via private stdin,
  offsets [0, 10, 20], 23 projected archived observations, terminal
  stop, archive idempotency and replay denial. No actual supplier request.
  Earlier TEST-NET mapping issue is resolved in the synthetic rehearsal.

Release decision: GO for consolidated offline candidate review, NO-GO
for actual supplier access. A successful synthetic run does not approve
the production host or any real credential. Before live execution:
1. Re-run applicable main-base checks at the consolidated head; no partial
   publication after skipped/failed required jobs. Reconcile the older
   drafts only after the consolidated commit is reachable from main.
2. Verify actual live launcher create/inspect/attach/cleanup with real
   Docker metadata (including explicit bounded temporary mounts and IPC).
   The hosted lab currently uses a dedicated CA bind and lab-specific
   adaptation; it does not establish that live preflight passes.
3. Review the production host separately: exact service and image
   identities, network membership, routing, DNS, IPv4/IPv6 filtering,
   metadata denial, database logs and storage, watchdog and crash
   recovery. Do not modify existing storefront traffic or services.
4. Establish pinned secret identity and bounded authorized retrieval;
   no secret in source, argv, logs or environment, no rotation or retry.
5. Execute one explicitly approved read-only window, at most three
   pages of ten, offsets 0/10/20, ten-second cooldown, stop on partial
   page/expiry/uncertainty. Preserve evidence; no recurring schedule.
6. Expose archived observed catalog rows to commercial candidate review
   only. No implicit cost verification, publishing, procurement or
   automatic commercial execution.

QA remains untouched. No live service install, AWS write, actual supplier
access, or production deployment is authorized by this document.

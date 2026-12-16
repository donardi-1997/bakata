# Políticas propuestas — censo inicial 1.000 y mantenimiento

**Estado: PROPOSAL / NOT APPROVED / NOT DEPLOYED.** No se creó el rol ni una
nueva autoridad permanente. No hay autorización para leer la página 14.
El censo real conciliado sigue en  130 productos / 13 páginas, siguiente 14.
Los IDs y ARNs de recursos existentes no son secretos. No contiene CA privada,
credencial de cliente, token ni catálogo real.

## 1. Política exacta del controlador IAM

Plantilla para validación: `infra/research-worker/catalog-census-controller.template.json`.
`aws cloudformation validate-template` fue exitoso y devolvió
`CAPABILITY_NAMED_IAM` (validación, no despliegue).

Rol nuevo propuesto: `BakataIntelligenceCatalogCensusController`. Trust solo
`rolesanywhere.amazonaws.com`, anclado a una **CA nueva independiente**, mismo
account y CN `bakata-intelligence-catalog-census-controller`. El perfil nuevo
requiere sesiones temporales de 900 segundos. **El lector y su anchor siguen
deshabilitados entre ventanas.** El perfil de control, carente de acceso a
secretos/proveedor, no es el perfil del lector.

Permisos identidad propuestos, sin wildcard de recursos excepto el prefijo
`reader-????????????????-profile` y `reader-????????????????-anchor` para schedules aún no emitidos:

| Capacidad | Recurso exacto |
|---|---|
| `GetProfile`, `EnableProfile`, `DisableProfile` | Perfil lector existente `e4832a27-3259-44e5-a53d-92bd746fa470` |
| `GetTrustAnchor`, `EnableTrustAnchor`, `DisableTrustAnchor` | Anchor lector existente `bab496f6-d084-4b2b-903a-4766c7f692f2` |
| `ListSchedules` | `*` obligatorio: AWS Scheduler no admite autorización IAM por recurso/grupo para esta operación. La petición en SDK sigue pasando `GroupName=bakata-prod-reader-stop`, inspecciona el token de paginación y falla cerrado si existe una página adicional. |
| `CreateSchedule`, `GetSchedule`, `DeleteSchedule` | `arn:aws:scheduler:us-east-1:${AWS::AccountId}:schedule/bakata-prod-reader-stop/reader-????????????????-{profile,anchor}` (dos patrones separados) |
| `iam:PassRole`, condición `iam:PassedToService=scheduler.amazonaws.com` | Sólo rol watchdog instalado `arn:aws:iam::765761474007:role/bakata-prod-reader-stop-watchdog-StopRole-0ypMK9tAkkcX` |

No permite `secretsmanager:*`, `dropi:*`, modificaciones IAM, `UpdateSchedule`,
`CreateScheduleGroup`, STS administrativo, ECS, Lambda al comercio, pedidos ni
publicación WooCommerce. `PassRole` no concede los permisos del executor al
controlador; el rol delegado sólo puede apagar exactamente esos mismos targets.
Las peticiones del SDK son construidas por el watchdog existente con ambos
`Disable` e inventario leído antes de habilitar.

La CA y clave privada del controlador se mantendrán fuera de Git y S3, en una
carpeta privada del host. Solo el PEM público se entregará a CloudFormation.
Servidor AWS existente: signing helper local con hash fijado y clientes SDK sin
perfil, metadata, cadena SSO, credenciales ambiente ni reintentos implícitos.
Crear el rol y el material criptográfico requiere aprobación explícita de esta
propuesta y posterior verificación contra outputs exactos.

## 2. Política de censo inicial solicitada

Archivo: `infra/research-worker/catalog-census-policy.initial.example.json`.

```json
{
  "schema": "bakata-real-census-policy-v2",
  "mode": "initial",
  "approved": false,
  "store": "1",
  "interval_seconds": 300,
  "pages_per_window": 10,
  "max_requests_per_day": 100,
  "total_request_budget": 100,
  "max_catalog_page": 100,
  "valid_until": null,
  "approval_ref": null,
  "goal_unique_products": 1000
}
```

Para activar, el operador deberá cambiar `approved` a `true`, aprobar una fecha
exacta de expiración no mayor a siete días y asignar un `approval_ref`
identificador. **Los valores actuales `null` aún no autorizan nada.**

Presupuesto: 13 llamadas históricas + **87** para llegar de la página 14 a la
100 si cada una devuelve diez nuevos IDs. El objetivo es hasta  1.000 únicos,
no una prueba de que exista exactamente ese total. La meta, un terminal parcial
o vacío, página 100, presupuesto agotado o expiración cierran el avance; no se
descontará una página nueva hasta reconciliar intentos exactos. La reserva
preactivación carga conservadoramente la ventana posible y libera solo
garantías verificadas. Un intento incierto queda cargado y bloquea.

Ritmo objetivo: diez páginas cada 300 s; pausa individual mínima 10 s, mismo
host aislado/mTLS, IP fija validada en el momento de uso, watchdog antes de
habilitar y egreso/cierre del lector en `finally`. **Esta tasa propuesta no es
una afirmación sobre un límite oficial de Dropi**, actualmente no documentado
en la evidencia de esta ejecución. Se aplica cualquier límite más restrictivo
observado/autorizado; no se reintentan errores 429/5xx ni respuestas inciertas.
Timeouts/deadlines, persistencia o captura incompleta bloquean la cadencia.
`Persistent=false`: no compensación acumulada ni tormenta de llamadas al
restaurar servicio.

## 3. Mantenimiento separado

`maintenance` opcional: intervalo configurable entre 6 y 24 horas, ventanas de
1–10 páginas, hasta 40 consultas/día y 280 acumuladas durante un plazo máximo
de siete días. Ejemplo desaprobado:
`catalog-census-policy.maintenance.example.json`. Es una autoridad distinta de
la fase inicial. **No se activa como continuación implícita de la meta 1.000.**
No añade autoridad para borrar historial ni deducir ausencia del proveedor.

## 4. Integración y activación pendientes

El checkpoint/coordinador utiliza los recibos locales existentes y una reserva
antes del acceso. Pruebas offline verifican: ventanas consecutivas, exportar el
leder archivado, actualización de checkpoint, meta, presupuesto agotado y
recuperación sin reejecución del transporte.

`reader_window` ya implementa control exclusivo por ventana; IAM real todavía
no existe. Antes de activar se necesita el adaptador productivo completo,
publicación exacta en `VisibleCatalogPanel`, adopción del seed 1–13 sin
recaptura e instalación de las unidades validadas. El timer es solo pulso
local de cinco minutos; la autoridad real siempre vuelve a leer el presupuesto,
la cadencia, el checkpoint y la caducidad aprobados. No depende de OpenCode
ni de una sesión SSO.

**Aprobación conjunta solicitada:** crear la identidad y CA del controlador con
estos permisos, validar la implementación exacta y, solo tras Full CI del SHA
revisado, instalar la política inicial aprobada y activar el timer hasta
1.000/terminal/presupuesto/expiración. No aprueba mantenimiento ni páginas 101+.
La ejecución consolidada sigue pendiente de la aprobación explícita.

[intelligence-catalog-census-recurring-policy.md]

## Recuperación del código local

El commit recuperado 634097c aún no estaba listo para operar. Se consolidó la
plantilla de #290 con perfil y anchor deshabilitados y presupuesto 100/100,
se eliminó el flock anidado, se vinculó la sesión al plazo reservado, se
materializó el ledger una sola vez, y se corrigió la composición deny/lease/
shape y el contexto PHP. Se reserva una copia de archivo activa bajo
catalog-census-archive; las evidencias históricas permanecen intactas.
Antes de desplegar sigue siendo obligatorio comprobar el arranque de las
barreras para nuevas ventanas recurrentes, las dependencias del host, la
adopción de los trece recibos reales y la primera ejecución supervisada.
No hay autorización nueva ni cambios en producción por este commit.

## Cierre recurrente al arrancar Docker

El drop-in `30-catalog-census.conf` añade, sin reemplazar los anteriores,
un cierre de emergencia para los intents durables de cada ventana. Debe
instalarse junto con una copia exacta de `research_live_census_boot.py` en
`/opt/bakata/research-census/boot/`, usando el PYTHONPATH de la release de
boot ya admitida. El root de coordinación debe existir antes de instalarlo.
No requiere credenciales, no abre el lector ni modifica el checkpoint.
Cada ejecución verifica los cierres anteriores, y excluye solo su propia
ventana durante la comprobación previa a la concesión. Un intent ilegible o
una forma sin intent bloquea el arranque en vez de permitir tráfico incierto.
El hook se instala únicamente después de revisar el paquete y el orden de
arranque real; no reiniciar Docker como parte de la instalación. El chequeo
histórico de identidad del daemon/comercio sigue siendo conservador: tras un
reinicio no se reanuda sin reconciliar la admisión del host. La seguridad de
boot no implica reanudación automática de un intento incierto.

## Paquete de instalación candidato

`scripts/research_census_release_package.py --commit <SHA exacto revisado> --output <ZIP nuevo>` genera un paquete determinista y verifica contenido contra Git, con SHA-256 y manifiesto. El runtime se destina a una release propia en `/opt/bakata/research-census/releases/<SHA>`; el hook de cierre se conserva en su ruta estable independiente. El ZIP contiene fuentes, unidades y política **no aprobada**, no datos reales ni material de PKI. Construir el paquete no instala nada ni activa el timer. El material criptográfico queda a cargo del procedimiento PKI autorizado; nunca transferir claves privadas al repositorio ni al paquete.

Preflight de lectura SSM c0e822a9-5bd6-433f-9d4d-73e4d2841154: auditoría SQLite íntegra, 13 páginas, 130 IDs, siguiente 14, 43 GiB libres (redondeado), 1133 MiB disponibles en esa medición; WordPress y MariaDB saludables, timer no instalado. No representa una prueba de capacidad durante captura. Antes de instalar, adoptar el historial sin nuevas llamadas, verificar imágenes/host, validar el paquete exacto, registrar transacción de instalación y mantener políticas desaprobadas.

## Distribución del paquete

Foundation checks conserva el ZIP verificado y `receipt.json` como artefacto `census-release-<job>-<run>-<attempt>` durante siete días, tanto en el carril paralelo como en el serial opt-in. La construcción usa el commit exacto del checkout (en PR puede ser el merge sintético); el recibo identifica ese SHA, no el head del PR. Solo es un candidato inactivo, no una autorización de instalación ni un despliegue: no contiene claves, no ejecuta AWS y no habilita servicios. La aceptación del artefacto completo requiere CI aprobado y revisión del canal de instalación autorizado. Se elimina así la necesidad de reconstruir el ZIP desde fuentes parciales en el servidor.


## Control manual en Intelligence — candidato

El botón «Leer todo el catálogo» registra una solicitud de recorrido inicial
con referencia catalog-<32 hex>, actor autenticado y caducidad de siete días.
No abre AWS, no llama a Dropi, no cambia el presupuesto ni instala un timer.
Capacidad de administración, POST, nonce y exclusión SQL; una sola solicitud
persistida sin sustitución ni reinicio desde WordPress. «Pausar nuevas
ventanas» revoca la señal de solicitud; no cancela una ventana ya reservada.
La reactivación/otra ronda queda fuera de este cambio y requiere reconciliación.

El runtime consulta la señal mediante CLI local fija, para modo initial
**y** maintenance (P2/REC-1: sin bypass por modo; ver § siguiente),
antes de reservar una nueva ventana bajo el lock existente. La política root
aprobada debe vincular approval_ref a la referencia del botón y expirar a más
tardar con ella. Ausencia, pausa, actor sin capacidad, CLI inválida o
inaccesible bloquean la nueva reserva. No se obtiene autoridad desde WP ni se
aceptan comandos, rutas, límites o secretos desde la solicitud. La identidad
controladora, policy y timer continúan pendientes de admisión. No confundir
solicitud registrada con ejecución en curso. La UI no publica aún un estado
verificado del watchdog o progreso del coordinador.

Para recorrido completo, 1000 es un objetivo intermedio, no una certificación
de cobertura. El operador deberá aprobar límites de páginas/solicitudes y
vencimiento; se puede configurar goal_unique_products hasta 20000 y
max_catalog_page hasta 2000 (límites técnicos, no presupuesto autorizado).
El fin observado, meta, presupuesto, expiración o error detienen el avance.
Una solicitud del botón no autoriza superar el límite ni resuelve páginas
inciertas. Las trece páginas históricas son el seed del censo; la lectura
correctiva de página 1 queda como observación separada, no página 14.


## Contrato de admisión PKI

Ver [contrato de admisión y custodia PKI](intelligence-catalog-controller-pki.md).
Define los criterios de entrega, renovación y cierre. No aprueba emisión,
activación ni presupuesto de consultas por sí mismo.


## Admisión recurrente: identidad de módulos y captura correctiva

Auditorías SSM de solo lectura 04ca9b15-ebc7-485c-bbc1-653306570ae2 y
dacfdcf6-ddca-4c98-95e5-c6146cb509e6, 2026-12-08: confirmados cuatro
archivos root:root 0600, sin enlaces adicionales, en
boot-install-b8324bc3 (preflight.py, install_authorized.py, accepted.json,
transaction.json). Se fijan sus SHA-256 en el runtime. La función de
inventario instalada observa cuatro unidades, sus enlaces y el drop-in
histórico; no se cambia el contrato del inventario. Se elimina la
importación genérica de preflight/install_authorized y la mutación de
sys.path, validando el conjunto antes de cargar bytes revisados en
módulos privados. Se exige adicionalmente el drop-in 25-stock-pilot-069c6f9
y el intent de cierre de la captura correctiva, con sus hashes y
verificación del stop real, antes de admitir una ventana recurrente.

Cualquier cambio de evidencia requiere revisión y nueva admisión: no hay
fallback ni reparación automática. Pruebas sintéticas de colisión de
módulos, deriva de archivos/permisos y stop ausente/inválido.
La auditoría solo leyó archivos no secretos y metadatos; no obtuvo
credenciales ni ejecutó los módulos instalados, no verificó todavía el
runtime recurrente sobre el host, no modificó unidades o firewall, no
consumió consultas ni generó identidad. Aún se requiere Full CI del SHA,
revisión del paquete y una admisión de instalación separada.


## Barridos recurrentes: auditoría por sweep, snapshots y delta (P2/P3)

La auditoría del bridge (`dropify_census.audit`) valida **por barrido**:
cada barrido empieza en la página 1 tras el terminal observado del
anterior. Se conservan las reglas intra-barrido (secuencia de páginas,
recibos/`attempt`, cierres sellados, sin intentos inciertos para cerrar,
IDs estrictamente crecientes y sin repetidos *dentro* del barrido); un
segundo barrido puede repetir identidades ya vistas. Un barrido parcial o
incierto no cierra, no se puede saltar con otro barrido y no declara
bajas. `pages_archived` es acumulado; `unique_products_observed` y los
contadores de stock describen el último barrido, y cada descriptor de
barrido lleva los hashes de sus propias páginas en orden.

Al observarse el terminal, el coordinador **congela** el snapshot de ese
barrido (`snapshots[]` en el checkpoint: esquema, número de barrido,
páginas, únicos, `page_hashes`, primera/última captura). El congelamiento
se liga a las páginas/recibos de ese barrido (join por hash), nunca al
latest histórico del bridge; `verified()` re-audita y exige que cada
snapshot congelado coincida con su barrido. Un `goal-reached` o un techo
de presupuesto **antes** del terminal no congelan snapshot ni producen
cobertura: siguen siendo paradas del avance, sin S0/S1 válido.

**Renovación de política.** Un digest de política distinto es una
renovación (nueva `approval_ref` y/o `valid_until` vigente), no un reset:
se conservan cargos acumulados, `budget_days` y contadores. La primera
adopción de un digest mantiene el tope de vida completo (`budget_baseline=0`:
los cargos del seed cuentan); al renovar, el tope se re-basa en el total
verificado ya cargado (`budget_baseline=budget_charged` en ese tick), de
modo que los cargos previos quedan verificables y nunca se cargan dos
veces (la liberación de la reserva no usada sigue en el cierre de
ventana). Sin renovación —mismo digest tras un terminal, política
ausente/no aprobada/expirada, pausa o solicitud WP ausente— el tick hace
pausa sin cargar nada. Tras un barrido completo, solo una renovación
inicia el barrido siguiente desde la página 1 (claim `sweep_start`
predecessorless ligado al digest del snapshot anterior, re-verificado por
`verify_sweep_claim` antes de cualquier efecto en `prepare_window`); en
mitad de barrido, la renovación continúa el mismo barrido desde
`next_page`. Semántica elegida para la solicitud WP: `require_admin_request`
exige solicitud vigente enlazada a la política en **ambos** modos (initial
y maintenance); pausa/cancelación WP devuelve `null` y bloquea la reserva.

**Comparador por snapshots (P3).** `compare_snapshots(S0, S1)` compara el
latest de cada snapshot **por identidad** (`external_id`), nunca por
posición de página ni offset: los duplicados exactos colapsan por
`(identity, observed_at, digest normalizado)`; el mismo
`(identity, observed_at)` con digest distinto es un error explícito de
conflicto (nunca latest arbitrario ni dedup silencioso); ante varias
observaciones por identidad manda el mayor `observed_at`. Clasifica
nuevos, eliminados (solo si **ambos** barridos están completos y
congelados; si no, quedan como ausencias no evaluadas) y modificados, con
desglose por los 9 campos reales del bridge: precio (`base_price`/
`suggested_price`, igualdad Decimal vía `changed()`: `"7000.00" ≡ "7000"`)
y stock (`simple_stock`) viejo→nuevo, más el resto de campos que difieran.
Sin cambio de digest normalizado no hay cambio. El artefacto delta
(`last_delta`, también en el recibo de la ventana que congela S1) vive en
el coordinador, sin escrituras comerciales. La barrera D9 manda aguas
abajo: el delta exacto solo incluye observaciones del plano host v2
(filas de otros planos quedan excluidas y contadas, nunca mezcladas).


## Ensayo de instalación y recuperación inactiva

La suite de paquete de censo verifica ahora el ZIP exacto del commit y
ensaya el orden de escritura en un TemporaryDirectory propio. Copia
release versionada, hook de cierre, service, timer, política inicial
desaprobada y, al final, el drop-in de recuperación. No instala nada en
rutas reales ni crea enlaces de activación. Conserva marcadores sintéticos
de checkpoint, archivo, guard existente y comercio. Se rechaza cualquier
destino preexistente antes de escribir el diario.

El diario liga commit, SHA-256 del paquete, bytes y modos candidatos.
La recuperación reconstruye el inventario desde el paquete verificado,
rechaza deriva de cualquier destino o diario corrupto antes de eliminar,
y solo retira archivos candidatos exactos; conserva evidencia, históricos
y directorios. Se simulan interrupciones después del diario, en la release,
en cada frontera de hook/unidades/política/drop-in y durante rollback,
seguido de recuperación repetida. Recibo
CENSUS_INSTALL_RECOVERY_REHEARSAL_PASS identifica límites ensayados.

Este ensayo es de filesystem, no una prueba real de systemd, nftables,
capacidad del host, carga de módulos root ni compatibilidad de arranque.
No crea identidad/controlador, no ejecuta AWS/Docker, no consulta Dropi
ni habilita el timer. Antes de instalar se necesita Full CI exacto,
artefacto de main validado, transacción de instalación aprobada y
preflight específico del host sin reiniciar el comercio.


## Instalador transaccional candidato (sin activación)

`scripts/research_census_install_transaction.py` introduce un motor de
instalación inactiva compartido por CLI y pruebas aisladas. Verifica el ZIP
contra Git y SHA-256; requiere checkout revisado bajo custodia root, paquete
y documento de admisión root:root 0600. La admisión
`bakata-census-install-admission-v1` debe registrar host, commit, SHA-256,
ejecución Full CI, referencia de aprobación, expiración de hasta un día y
estado `INACTIVE_INSTALL_APPROVED`. El documento es una declaración del
canal autorizado, no una consulta independiente de GitHub ni una firma
criptográfica. No se debe emitir hasta completar los controles pendientes
del preflight real. La política de lectura permanece desaprobada.

El motor reserva un lock persistente no bloqueante y un diario ligado a la
admisión y al inventario. Valida ancestros, permisos y ausencia de destinos,
crea directorios privados vacíos de coordinación y archivo antes del hook,
escribe cada fichero en staging exclusivo con fsync y renameat2
RENAME_NOREPLACE. El drop-in se escribe al final. No crea enlaces de
activación, no usa daemon-reload, no inicia unidades y no reinicia Docker.
La validación de unidades del host usa systemctl show y systemd-analyze
verify; solo tras ella y la comprobación de bytes y modos se emite
CENSUS_INACTIVE_INSTALL_PASS. La compatibilidad real de systemd sigue
pendiente; el motor no ejecuta systemd en fixtures.

Rollback exige el mismo ZIP, SHA, admisión y diario íntegro, ausencia de
actividad/activación/controlador y raíces de censo vacías. Rechaza toda
deriva antes de borrar; retira solo destinos exactos y staging candidato
compatible, conserva lock, diario, recibos y directorios. Una instalación
interrumpida después del diario admite rollback reanudable, no reinstalación
automática. Un staging del propio diario interrumpido antes de publicarlo
bloquea cualquier instalación hasta revisión manual (aún no se habrán
escrito destinos). Tras adopción o activación se exige otro procedimiento
de recuperación. No se considera probado un corte eléctrico real.

Las pruebas de Foundation checks ejercen el mismo motor sobre directorios
temporales: interrupciones, staging, rollback repetido, lock concurrente,
conflictos, deriva, corrupción del diario y preservación de historial.
No ejecutar CLI productiva hasta Full CI del SHA de main, transferencia
verificada, revisión de custodia del checkout, preflight y aprobación
separada. No crear identidad ni copiar historial dentro de esta transacción.


## Integridad de la adopción histórica (candidato)

El inventario real observado contiene tres ventanas 1–3, 4 (cierre sellado
del alcance original 4–13) y 5–13; el ledger final histórico es un archivo
regular root:33 0640, permitido por el contrato de PilotLedger. No se cambia
su propietario ni modo. Los ensayos operativos de producción permanecen
pendientes: la validación inicial de metadatos exigía 0600 y la ejecución
ajustada fue bloqueada por el canal. Este cambio no ejecuta ese procedimiento.

Las adopciones históricas abren el ledger existente en modo SQLite read-only
y query_only, comprueban integridad, esquema, ruta canónica y ausencia de
sidecars. No se recupera un journal ni se modifican filas de origen.
La adopción de varias ventanas valida el inode del archivo registrado,
ausencia de destinos, auditoría completa, secuencia exacta del ledger final,
hashes, reservas, recuentos y frontera final antes de registrar el claim.
Retiene un snapshot acotado de los registros (32 MiB en total; un seed mayor
requiere un procedimiento revisado por separado) y reaudita los bytes copiados
y la evidencia original antes de avanzar el checkpoint. Si falla tras el
claim, conserva el estado adopting y no permite reejecución automática ni
saltos de página. La recuperación de una adopción parcial sigue siendo
manual; no borrar ni reconstruir el checkpoint para sortear el bloqueo.

Las pruebas sintéticas reproducen 13 páginas, 130 IDs, siguiente 14, el
cierre sellado, el ledger 0640, ausencia de solicitudes nuevas y la política
no aprobada. También verifican conflictos, diferencias de reserva/frontera,
sidecars, deriva de copias, preservación de bytes y modos originales y
bloqueo de adopción repetida. No prueban datos productivos ni crean identidad,
ejecutan proveedores o modifican el runtime instalado. Se requiere Full CI
y una admisión independiente de cualquier cambio de release productiva.

# Lector de censo Dropi - solicitud de instalación y activación

Fecha: 2026-12-09. Estado: **SOLICITUD / NO EJECUTADA**. Este documento pide
autorizaciones concretas; no crea identidades, no instala, no activa y no
consulta a Dropi. Cuenta/región: `765761474007` / `us-east-1`.
Instancia PROD vigente: `bakata-prod-2gb`, hostname `ip-172-26-0-229`,
IP privada `172.26.0.229`, nodo SSM `mi-071156ed6317fad48`. TEST no se modifica.

Las identidades históricas del host anterior (`mi-03c850e1e5e8f0cc5` /
`ip-172-26-1-7`) se conservan únicamente como evidencia en documentos de
captura y pruebas de binding retirado; no son destinos válidos y no se
reescriben.

## 0. Estado verificado del host y del paquete (2026-12-09)

- PROD confirmado por SSM y Lightsail: `bakata-prod-2gb` running,
  `ip-172-26-0-229`, `172.26.0.229`, `mi-071156ed6317fad48` Online,
  50 GiB libres.
- No existe `/etc/bakata/research`, `/var/lib/bakata-research`,
  `/opt/bakata/research` ni las unidades `bakata-catalog-census.*`.
- Falta `/opt/bakata/credential-broker/aws_signing_helper`; el contrato PKI
  exige SHA-256 `3553fdc515e5682541a9ebdd37031ec7f461169aa13ccbb6fbd5b7259644113d`.
- Falta `/etc/systemd/system/bakata-live-egress-stop.service`; la unidad
  versionada se marca cleanup-only hasta revisar el boot ordering.
- No hay checkout root del SHA en el host; el instalador lo exige.
- Paquete de censo de `main` `a30a1c5`: `CENSUS_RELEASE_PACKAGE_VERIFIED`,
  65 archivos, 480.934 bytes, SHA-256
  `8de9eea1614218f01207d9672fe177f5121f4ff9a47de0ff48a52a13304d2fec`,
  `activation=false`.

Consecuencia: A y C fallan cerrado en sus gates actuales; B depende de A.

## 0.1 Recuperación propuesta desde snapshot

Lightsail conserva `bakata-prod-migration-20261208-baseline`, snapshot de
`bakata-dev-2gb` (el host de producción anterior), 60 GB, `available`,
creado `2026-12-08T21:32Z`, posterior a la captura de páginas 5-13 y a su
reconciliación. Propuesta:

1. Crear una instancia o volumen temporal sin IP pública ni DNS, en una
   ventana exclusiva.
2. Leer solo lo necesario: `/var/lib/bakata-research` (ledger, archivo puente
   y ventanas), el helper con su hash fijado y las unidades de boot/egress.
3. Verificar hashes y copiar por el canal autorizado; no ejecutar nada del
   snapshot.
4. Eliminar la instancia/volumen temporal y conservar la evidencia.

Requiere autorización explícita: crea recursos AWS temporales y costo.
Alternativa si se rechaza: iniciar un censo nuevo desde página 1 con el
catálogo existente como historial, sin reconstruir presupuesto desde
WordPress.

## 1. Independencia de Dropify comercial

El lector aislado de Bakatá Intelligence no depende de la activación comercial
de Dropify:

- Usa su propia identidad de lector (`bakata-prod-dropi-catalog-reader`) y su
  propio secreto `bakata/research/dropify/intelligence-38PitQ`.
- Usa el proxy de egreso aislado, mTLS, watchdog y barreras de parada propias
  del runtime de censo.
- No lee credenciales del plugin comercial, no escribe en WooCommerce y no
  publica productos. Solo proyecta páginas autorizadas hacia el catálogo
  observado de Intelligence.
- La única dependencia compartida es el proveedor Dropi y la cuenta de tienda
  autorizada; no la conectividad del plugin comercial.

Si el lector aislado no puede operar, no se sustituye por el plugin comercial
ni se amplía la red de PROD. Si la conectividad de Dropify comercial cambia,
el lector conserva su contrato independiente.

## 2. Autorizaciones solicitadas

Cada punto requiere aprobación explícita, referencia y ventana. El operador
debe completar `approval_ref`, SHA, ejecución Full CI y fechas exactas antes de
ejecutar. Sin ellas, el estado permanece bloqueado.

### A. Material PKI del controlador

- Procedimiento: `scripts/research_catalog_controller_pki.py` (candidato ya
  revisado).
- Vigencias aprobadas: CA 365 días; certificado cliente 90 días; revisión a 30
  días; renovación manual.
- Custodia: `/etc/bakata/research/catalog-controller-ca` (CA) y
  `/etc/bakata/research/catalog-controller-identity/client` (cliente), en el
  servidor, root:root, 0700/0400, sin exportar claves.
- Recibo administrativo requerido: `bakata-controller-pki-issuance-v1` con
  host, `PKI_ISSUANCE_APPROVED`, `approval_ref`, `source_sha`, `full_ci` y
  `valid_until` (máximo 24 h).
- Lo que se solicita: autorizar la emisión local y la custodia descrita.
  No se solicita publicar claves ni reutilizar CA del lector, broker o pilotos.

### B. Stack IAM del controlador (inactivo)

- Plantilla versionada: `infra/research-worker/catalog-census-controller.template.json`.
- Stack dedicado nuevo (nombre propuesto:
  `bakata-intelligence-catalog-census-controller`).
- Recursos exactos: rol `BakataIntelligenceCatalogCensusController`, perfil
  `bakata-intelligence-catalog-census-controller` (900 s) y anchor
  `bakata-intelligence-catalog-census-controller-ca`. Perfil y anchor nacen
  **deshabilitados**.
- La CA pública se pasa como parámetro. La clave privada nunca se pasa.
- Permisos ya definidos en la plantilla: solo perfil/anchor exactos del lector,
  schedules de watchdog con prefijo exacto, ListSchedules y PassRole al rol
  watchdog de solo apagado. No incluye secretos, escritor, IAM, ECS ni Lambda.
- Lo que se solicita: crear el stack y aceptar sus tres outputs. La creación no
  autoriza activar el lector ni consumir llamadas.

### C. Runtime inmutable e instalación inactiva

- SHA de origen: el SHA revisado de esta rama que supere Full CI.
- Construir el paquete determinista:
  `python scripts/research_census_release_package.py --commit <SHA> --output <ZIP>`.
- Verificar ZIP, manifiesto y SHA-256 contra el árbol Git exacto.
- Instalar con `scripts/research_census_install_transaction.py` solo desde un
  checkout revisado bajo custodia root y con admisión
  `bakata-census-install-admission-v1` (`INACTIVE_INSTALL_APPROVED`, host,
  commit, SHA-256, ejecución Full CI, `approval_ref`, expiración máxima 1 día).
- Rutas: release versionada en `/opt/bakata/research-census/releases/<SHA>`,
  unidades `bakata-catalog-census.service` y `.timer`, hook de cierre de
  arranque y política root inicial **no aprobada**.
- Lo que se solicita: autorizar la instalación inactiva. No se solicita
  `daemon-reload`, habilitar el timer ni reiniciar Docker o el comercio.

### D. Recuperación del checkpoint histórico

Evidencia conocida: el catálogo restaurado tiene 130 identidades y 220
observaciones, pero los directorios del censo anterior están ausentes en el
host. El conteo WordPress **no** es presupuesto ni checkpoint.

- Si el ledger y archivo originales (BIF-01 y las ventanas 4-13) se recuperan
  con hashes verificables, se solicita autorizar `adopt-pilot`/`adopt-windows`
  en modo lectura, sin reemitir ninguna página consumida.
- Si no se recuperan, se solicita autorizar una identidad de censo nueva desde
  la página 1 con archivo nuevo, sin reconstruir presupuesto desde WordPress y
  conservando el catálogo observado existente como historial separado.
- Lo que se solicita: decisión explícita entre A) adoptar evidencia
  recuperada o B) iniciar censo nuevo. Ambas excluyen reejecutar páginas
  históricas y ambas mantienen `coverage_verified=false`.

### E. Política root del censo

Archivo propuesto (aprobado solo dentro de la ventana autorizada):
`infra/research-worker/catalog-census-policy.census.example.json`.

| Campo | Valor propuesto | Motivo |
|---|---|---|
| `mode` | `initial` | Recorrido único completo. |
| `approved` | `false` en el ejemplo; `true` solo con la aprobación | Ningún default autoriza. |
| `store` | `"1"` | Tienda exacta del contrato. |
| `interval_seconds` | `300` | Cadencia mínima ya revisada. |
| `pages_per_window` | `10` | Contrato vigente del worker. |
| `max_requests_per_day` | `300` | Holgura para 10 páginas/5 min. |
| `total_request_budget` | `1500` | Cubre ~1.000 páginas + margen. |
| `max_catalog_page` | `1200` | Detecta el terminal más allá de 1.000 si hiciera falta. |
| `goal_unique_products` | `10000` | Corta al llegar a la referencia 9.999 + 1. |
| `valid_until` | Operador: máximo 7 días | Requerido. |
| `approval_ref` | Debe ser la referencia `catalog-<32 hex>` de la solicitud WP | Liga la política al botón. |

La política es inmutable para el checkpoint: cambiarla exige conciliación
explícita y no reinicia el presupuesto. El piloto y el censo completo deben
compartir esta misma política.

### F. Ventana del piloto real

Con la política E instalada y el lector admitido:

1. Una sola ejecución del servicio (`systemctl start bakata-catalog-census.service`),
   máximo una ventana de 10 páginas / 100 productos, con pausa mínima de 10 s.
2. Detener al llegar a página terminal, meta, techo, presupuesto o expiración.
3. Pausar desde Intelligence y verificar que no se reserva una nueva ventana.
4. Reanudar y verificar la siguiente ventana; volver a pausar.
5. No ejecutar «Cancelar» en el piloto real: la cancelación es final para la
   solicitud y bloquearía el censo completo. Su contrato ya se prueba offline
   y en la instalación desechable de CI.
6. Recuperación: si una ventana queda incierta, ejecutar solo
   `catalog_census_runtime --reconcile-active` (lectura y conciliación), sin
   reintentar la página. La prueba de interrupción forzada se hace en CI, no en
   PROD.
7. Evidencia: salida JSON del estado, auditoría del archivo, publicación
   verificada en WordPress, `coverage_verified=false` y cero cambios de
   comercio/pedidos.

### G. Censo completo

Tras el piloto y con la misma política:

- Mantener el timer con la cadencia aprobada hasta terminal observado, meta,
  techo de página, presupuesto o expiración.
- Supervisar la telemetría del PR #325: descubiertos, capturados, actualizados,
  pendientes, fallidos, inciertos, duplicados, velocidad, checkpoint y ETA.
- Pausar ante cualquier página incierta, error de publicación o deriva de
  identidad; conciliar antes de continuar.
- No inferir cobertura ni total del proveedor. La referencia 9.999 es del
  operador.
- Cierre: lector deshabilitado y verificado, egreso cerrado, schedules propios
  eliminados, recursos del piloto ausentes, comercio sano y sin reinicio.

## 2.1 Preparación de A, B y C (instalación inactiva)

Estado: código y contratos listos para revisión; **nada ejecutado**. Los
instaladores y el preflight de arranque fijan el host vigente
`ip-172-26-0-229`.

### A. PKI del controlador

- `scripts/research_catalog_controller_pki.py` exige raíz, host exacto,
  política no aprobada, unidades ausentes, sin watchdogs, sin ventanas activas
  y checkout bajo custodia.
- Comando, solo con el recibo administrativo aprobado:
  `python scripts/research_catalog_controller_pki.py --approval <recibo.json>`
- Salida esperada: recibo de huellas y fechas; CA y cliente en 0700/0400; sin
  claves en stdout, Git, S3 ni SSM.
- Foundation checks ya ensaya el motor con claves sintéticas y cuatro
  fronteras de interrupción.

### B. Stack IAM del controlador

- El stack debe nacer con perfil y anchor **deshabilitados**.
- Comando de referencia (el PEM público de la CA se entrega por archivo local):
  `aws cloudformation create-stack --region us-east-1 --stack-name bakata-intelligence-catalog-census-controller --template-body file://infra/research-worker/catalog-census-controller.template.json --parameters ParameterKey=ControllerCaCertificate,ParameterValue="$(cat <CA_PUBLIC_PEM>)" --capabilities CAPABILITY_NAMED_IAM`
- Readback: tres outputs, `aws rolesanywhere get-profile` y
  `get-trust-anchor` con `enabled=false`, y simulación de acceso permitido y
  denegado contra los targets exactos. Crear no activa.

### C. Runtime inmutable

- Requisito: SHA definitivo y ejecución Full CI exitosa registrada.
- `python scripts/research_census_release_package.py --commit <SHA> --output <ZIP>`
- `sha256sum <ZIP>` y comparación con el manifiesto verificado contra Git.
- Admisión `bakata-census-install-admission-v1` con
  `state=INACTIVE_INSTALL_APPROVED`, `host=ip-172-26-0-229`, `commit`,
  `package_sha256`, `full_ci` (ID de ejecución), `approval_ref` y
  `valid_until` (máximo 24 h).
- `python scripts/research_census_install_transaction.py install --package <ZIP> --commit <SHA> --sha256 <DIGEST> --admission <JSON>`
- No hace `daemon-reload`, no habilita el timer y no reinicia Docker ni el
  comercio. El rollback exige el mismo ZIP/SHA/admisión/diario y ausencia de
  actividad o activación.

## 2.2 Recuperación de checkpoints y reobservaciones

Decisión de recuperación (bloque D):

1. Buscar el ledger y archivo originales (BIF-01 y ventanas 4-13) con hashes
   verificables. Si aparecen, adoptarlos en modo lectura con
   `adopt-pilot`/`adopt-windows`; nunca reemitir una página consumida.
2. Si no aparecen, **no** reconstruir checkpoint ni presupuesto desde
   WordPress: iniciar una identidad de censo nueva desde página 1 con archivo
   nuevo, conservando el catálogo observado como historial separado.
3. Evidencia parcial o mezclada se bloquea para revisión. El PR #310, ya
   integrado en `main` `a30a1c5`, endurece la adopción histórica: exige las
   ventanas originales, un ledger piloto final cerrado y re-auditoría de las
   copias durables antes de avanzar el checkpoint.

Reobservaciones históricas:

- Clave de observación: `(tienda, ID, instante UTC)`. Un ID puede reaparecer en
  otra ronda sin sobrescribir la observación anterior.
- La vista más reciente deduplica identidades para el estado actual; el
  historial conserva todas las observaciones.
- Una reobservación suma a `repeated_observations`, no a `discovered`.
  `new`/`updated`/`unchanged` se calculan por diferencia de campos.
- La ausencia en una ventana parcial no prueba eliminación ni stock cero.
- Los precios mostrados no son costos verificados.

## 3. Evidencia previa que ya existe

- Suite Intelligence en Linux: 1086 tests OK, 22 skipped.
- Contratos BCI Fast: 139 tests OK más comprobaciones estáticas y Compose.
- Navegador CI del panel de captura: controles y telemetría validados en la
  instalación desechable.
- Ensayo de instalación/rollback del paquete de censo: en CI, con directorios
  temporales.

Esta evidencia no es una captura real ni una autorización.

## 4. Lo que no se hará

- No modificar TEST, pagos, pedidos, credenciales comerciales ni el plugin
  Dropify comercial.
- No ampliar la red `internal` ni añadir permisos globales de dominio.
- No ejecutar el backlog de cron ni tareas comerciales antiguas.
- No publicar productos ni enviar pedidos al proveedor.
- No declarar cobertura completa sin terminal observado y sin total del
  proveedor.

## 5. Formato de aprobación

El operador puede aprobar por bloques. Cada aprobación debe indicar: bloque
(A-G), `approval_ref`, SHA exacto, ejecución Full CI, fecha de expiración y
responsable. Sin esos datos, el runtime falla cerrado y no reserva ventanas.

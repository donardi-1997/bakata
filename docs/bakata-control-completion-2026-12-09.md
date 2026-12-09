# BCO-12a — finalización de Control: auditoría e identidad (2026-12-09)

Estado: en curso. Base `origin/main` 44d03a5; rama `feat/control-release-management`.

## Inventario AWS verificado (perfil `bakata`, us-east-1)

| Ambiente | Lightsail | IP pública / privada | SSM | Estado |
| --- | --- | --- | --- | --- |
| PROD | bakata-prod-2gb | 98.86.5.107 / 172.26.0.229 | mi-071156ed6317fad48 | running, Online |
| TEST | bakata-qa-2gb | 34.197.184.42 / 172.26.4.126 | mi-0a10430256ad6f22d | running, Online |

El propietario eliminó la instancia física `bakata-dev-2gb` (BCO-11c). El nodo
SSM `mi-03c850e1e5e8f0cc5` aparece `ConnectionLost` y no es un destino válido.
La IP estática conserva el nombre histórico `bakata-dev-ip`; el nombre del
recurso no identifica al host.

## Hallazgos de auditoría

- Control está publicado en `https://control.bakata.store/` (HTTP API
  `xgi9qv4d2i`, Lambdas shell/data, collectors fast/slow/billing, Cognito
  `bakata-control-portal-users`, ACM ISSUED). Es solo lectura; los despliegues
  están deshabilitados en la UI.
- Referencias obsoletas a `bakata-dev-2gb` / `mi-03c850e1e5e8f0cc5` /
  `ip-172-26-1-7` en `collect_p0.py`, `host_observer.py`,
  `collectors-template.json`, fixtures y documentación.
- El secreto `bakata/github-control/app-private-key` existe pero **no tiene
  versión AWSCURRENT**: el propietario aún no cargó la clave de la GitHub App
  (App 6122381, installation 190603086). Sin esa clave el backend no puede
  autenticar escrituras GitHub; las lecturas del repositorio público sí son
  posibles sin credencial.
- Único environment GitHub existente: `production` (branch policy). No hay
  environment `qa`/`test`.
- No existe workflow de despliegue a PROD; QA deploy (`qa-deploy.yml`) apunta
  al stack `bakata-bqi-qa`, que ya no existe. El mecanismo real de PROD es
  host-side con journal `/var/lib/bakata-production-release`.

## Bloque completado: reconciliación de identidad

- `scripts/bakata_ops_inventory.py`: productores solo `bakata-prod-2gb`; el
  nombre eliminado deja de poder identificar producción.
- `infra/ops-control/collect_p0.py` y `host_observer.py`: identidad derivada
  del registro de destinos o verificada contra él; sin literales del host
  eliminado.
- `infra/ops-control/collectors-template.json`: trust del host-evidence writer
  re-apuntado a `BakataProdSSMRole` / `AROA3ESXQZXLTSJCD7ULG:mi-071156ed6317fad48`.
  El stack desplegado conserva el trust anterior hasta actualizarlo con
  aprobación (cambio IAM).
- Fixtures y tests actualizados; nuevos tests negativos: el nombre eliminado no
  es producción y los collectors deben coincidir con el registro.

Evidencia local: `python scripts/test_bakata_control_portal.py` 21/21 OK;
`python scripts/test_bakata_ops_dashboard.py` 15/15 OK;
`python scripts/test_bci_release_targets.py` 17/17 OK (lectura UTF-8).

## Bloque completado: núcleo de Release Management

`infra/ops-control/release_center.py` (backend puro, sin AWS SDK ni shell):

- Inventario acotado de commits de main con paginación (`commits`).
- Estado de CI por SHA exacto; un fallo reciente nunca queda oculto por un
  éxito anterior (`ci_state`).
- Full CI estricto: run más reciente de main para el SHA, concluido con éxito
  y los siete jobs requeridos en success (`full_ci`).
- Artefacto BPR de tienda ligado al SHA exacto por título, run/attempt y
  nombre; distingue listado, caducado y ausente (`store_artifact`).
- Pertenencia a main por compare con merge-base exacto (`ancestry`).
- Versión desplegada por ambiente desde deployments, saneada (`deployed`).
- Elegibilidad explícita con todos los motivos; nunca sustituye el SHA
  (`eligibility`).
- Petición inmutable con correlation ID determinista e idempotencia
  (`plan`, `same_request`), máquina de estados cerrada (`transition`),
  seguimiento de run exacto (`track`) y rollback solo a una versión
  verificada (`rollback_target`).
- `dispatch` solo acepta el adaptador fijo revisado. Hoy PROD no tiene
  workflow de despliegue y TEST está pausado, por lo que ambos quedan
  bloqueados con motivo explícito; no existe dispatch arbitrario.

Evidencia local: `python scripts/test_bakata_ops_release_center.py` 13/13 OK;
el test se ejecuta en `ops-control-validation.yml`.

## Bloque completado: Release Center en el portal

- `infra/ops-control/release_center.py` ampliado: `main_ci` (una sola consulta
  agrupada por SHA, sin una llamada por commit) y `release_overview` (commits,
  CI por SHA, artefacto, ambientes desplegados, adaptadores y
  `deploy_enabled` derivado; `full_ci_verified` siempre false en la lista).
- `infra/ops-control/portal.py`: lector GitHub con origen fijo
  `api.github.com/repos/donardi-1997/bakata`, rutas permitidas, límite de 1 MiB,
  token opcional solo en backend (`GITHUB_TOKEN`), caché en `/tmp` de 10 minutos
  por página y saneo estricto. `GET /api/overview?page=N` valida 1..20 y añade
  `github`; cualquier fallo devuelve `github-unavailable` sin texto de excepción.
- `infra/ops-control/app.js` + `index.html`: subsección de versiones y commits de
  main con PROD/TEST, estado de CI, artefacto, despliegues observados y
  paginación; indica explícitamente que CI no certifica el artefacto.
- `scripts/package_bakata_control_portal.py` incluye `release_center.py`.

## Bloque completado: contrato de despliegue

- `scripts/bakata_ops_deploy.py`: consume el plan autenticado existente
  (`bakata-control-release-plan-v1`), exige SHA exacto de main, CI estricto y
  binding BPR fijado, frase de autorización exacta por destino, petición
  inmutable con correlation ID, idempotencia, máquina de estados y rollback solo
  a versiones verificadas. Nunca ejecuta: el adaptador por destino es una
  allowlist cerrada. PROD: `host-adapter-not-provisioned`; TEST:
  `qa-paused-until-owner-alignment`.
- `.github/workflows/ops-deploy.yml`: preparación autenticada + petición
  inmutable + ensayo de aprobación protegido (`environment: production`),
  concurrencia `ops-deploy-<target>` sin cancelación. No contiene paso de
  ejecución mientras el adaptador no exista.

Evidencia local: `test_bakata_control_portal.py` 23/23, `test_bakata_ops_deploy.py`
9/9, `test_bakata_ops_release_center.py` 15/15, `test_bakata_ops_release.py` 18/18,
`test_bakata_ops_dashboard.py` 15/15, `test_bci_release_targets.py` 17/17;
`bci_security.py` y `bci_parallel.py --check` conformes; navegador
`node qa/ops-control-portal.mjs` PASS (con las correcciones del operador:
`list.childElementCount` y selectores de enlaces que excluyen
`#release-commits a`).

## Bloque completado: núcleo del ejecutor de releases de PROD

`scripts/bakata_prod_release_executor.py` (rehearsable, sin AWS/Docker real):

- Comparte el lock persistente `/run/lock/bakata-candidate-ops.lock` y el
  marcador `/var/lib/bakata/production/installation-in-progress` con el
  respaldo de producción del Agente 3: el respaldo se niega durante una
  instalación y la instalación se niega si el marcador ya existe.
- Lock exclusivo no bloqueante con verificación de propietario, tipo regular y
  modo 0600.
- Respaldo verificado obligatorio: manifiesto SHA256 completo, bytes
  coincidentes, dump gzip con `CREATE TABLE`, archivo WordPress con
  `wp-config.php` y antigüedad máxima de 24 h.
- Release inmutable verificada contra `release-manifest.json` (rutas relativas
  sin traversal, digest por archivo, límite de entradas).
- Cambio de puntero atómico (`os.replace` de symlink temporal), journal durable
  con fsync y estados `switching` → `verifying` → `succeeded`/`rolled-back`.
- Fallo de smoke restaura exactamente el puntero anterior; `recover` reconcilia
  una interrupción y nunca promueve ante ambigüedad.

Evidencia: `test_bakata_prod_release_executor.py` 15/15 OK en Linux (WSL
Ubuntu-24.04; incluye lock, switch atómico, rollback y recuperación) y
15 con 10 skipped en Windows (solo las pruebas POSIX quedan omitidas).
Integrado a `ops-control-validation.yml`.

## Operaciones AWS preparadas (no ejecutadas)

Ventana exclusiva de PROD asignada al Agente 3: estas operaciones permanecen
suspendidas hasta que comunique el cierre.

1. Actualización del stack `bakata-control-collectors` con
   `infra/ops-control/collectors-template.json` (trust de `HostWriter` de
   `BakataDevSSMRole/mi-03c850e1e5e8f0cc5` a
   `BakataProdSSMRole/mi-071156ed6317fad48`; `HostAssume` sobre el rol vigente).
   Es un cambio IAM sobre un componente compartido: requiere coordinación con
   el Agente 3/operador, `EnableCollection=true` conservado y Full CI del SHA
   exacto. No ejecutarlo durante una operación de recuperación de PROD.
2. Despliegue del portal: empaquetar con `package_bakata_control_portal.py`,
   publicar con `bakata_control_portal_publish.py --publish`, y actualizar el
   stack `bakata-control-portal` (PackageKey/PackageVersion). Sin cambios de
   rutas ni IAM. Coordinar con el operador.

## GitHub App: permisos necesarios para completar

- App ID `6122381`, installation ID `190603086`; secreto
  `bakata/github-control/app-private-key` sin versión AWSCURRENT.
- Para el Release Center de solo lectura: `Actions: read`, `Contents: read`,
  `Deployments: read`, `Metadata: read` (implícito).
- Para despachar workflows: `Actions: write` sobre el repositorio exacto.
- El propietario debe cargar la clave PEM directamente en Secrets Manager
  (nunca por chat, PR, log ni historial de shell) y el backend debe recibirla
  por referencia; el portal nunca la expone al navegador.
- Mientras no exista la clave, las lecturas públicas funcionan sin credencial y
  las escrituras quedan bloqueadas.



- Dos ambientes funcionales: PROD y TEST (= `qa` en contratos). Sin tercer DEV.
- No se renombra Lightsail ni la IP estática; se identifican por ARN/ID SSM.
- Los datos actuales, históricos, obsoletos y desconocidos se distinguen; nunca
  se presenta evidencia caducada como actual.

## Pendiente

- Release Management en el portal (commits de main, CI, artefactos,
  elegibilidad, selección de SHA exacto, seguimiento, historial, auditoría).
- Ejecutor de despliegue: reutilizar el pipeline existente; PROD carece de
  workflow y QA carece de stack destino.
- Actualizar el stack de collectors (IAM) y desplegar la nueva versión del portal.
- Cargar la clave de la GitHub App (acción del propietario) para habilitar
  escrituras autenticadas desde el backend.
- Backups recurrentes independientes, Intelligence/lector Dropi, TLS público.

## BCO-12b - contrato del adaptador de despliegue a PROD

Rama `feat/control-prod-deploy-adapter` desde `origin/main` `d8a3738`.

- `infra/ssm/Bakata-Prod-Deploy.json`: documento SSM schema 2.2 con exactamente
  dos parámetros estrictos (`Sha` 40 hex, `CorrelationId` 64 hex,
  `interpolationType: ENV_VAR`), un único paso y `exec` fijo a
  `/usr/local/sbin/bakata-prod-release`. Sin comandos, rutas ni entorno
  suministrados por el invocador.
- `infra/ops-control/prod-deploy-adapter-binding.json`: binding de cuenta,
  región, instancia, nodo SSM, documento no instalado, rol OIDC no configurado
  y coordinación con el Agente 3 (lock compartido, marcador, raíz de respaldo,
  releases, puntero y journal). Activación `blocked`.
- Pruebas: `scripts/test_bci_prod_deploy_document.py` 3/3 (parámetros,
  ejecutable único, binding contra las constantes del ejecutor).
- Pendiente para activar: crear el documento y el rol OIDC (IAM), instalar el
  wrapper en el host y cargar el artefacto; todo dentro de la ventana
  coordinada de PROD.

## BCO-12c - verificación independiente de la publicación del portal

Rama `feat/control-publication-verifier`.

`scripts/verify_control_portal_publication.py` correlaciona tres hechos
independientes para la versión exacta desplegada, en solo lectura:

1. Puntero del stack `bakata-control-portal` (`PackageBucket`, `PackageKey`,
   `PackageVersion`), con clave `releases/<sha>/<sha256>/portal.zip`.
2. Objeto S3 exacto por `--version-id` con checksum, longitud, cifrado y SHA-256
   recalculado sobre los bytes descargados.
3. Bytes realmente servidos por `https://control.bakata.store` (`/`, `/app.js`,
   `/config.json`): app y shell idénticos al paquete, configuración con origen
   exacto y sin claves extra, y presencia del marcador del Release Center.

Cualquier discrepancia produce NO-GO; un parámetro de stack por sí solo no se
acepta como prueba. Ejecución real 2026-12-09: NO-GO con causa precisa
`release-center-marker-missing`, coherente con que la versión publicada aún no
contiene el Release Center. Pruebas: `test_verify_control_portal_publication.py`
8/8 (paquete nuevo y antiguo, bytes servidos distintos, marcador ausente,
configuración inválida, cuenta incorrecta, puntero/objeto inexactos, origen
fijo y límite de tamaño).

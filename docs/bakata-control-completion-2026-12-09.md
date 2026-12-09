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

## Decisiones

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

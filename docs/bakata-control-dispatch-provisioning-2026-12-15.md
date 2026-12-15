# Aprovisionamiento del despacho de producción (2026-12-15)

Estado: custodia del host y permisos de despacho preparados y verificados. La
transacción viva idempotente queda pendiente de ventana coordinada con A3.

Ardi autorizó el E2E sin cambiar el release en ejecución. No se habilita venta,
pago ni un despliegue de código distinto.

## 1. Custodia del ejecutor en `bakata-prod-4gb`

Instalado desde el paquete direccionado por contenido
`infra/ops-control/control-runtime-package-v1.json` (14 archivos, 149 440
bytes) mediante SSM, con verificación SHA-256 por archivo:

- `/usr/local/lib/bakata/release_executor.py`
- `/usr/local/lib/bakata/scripts/...` (runtime adapter, boot, upstream,
  executor, mounts, BPR, backups, composite runtime)
- `/usr/local/sbin/bakata-prod-release` (0755)

Precondiciones verificadas en el host:

| Comprobación | Resultado |
| --- | --- |
| `verify_backup(/var/backups/bakata-prod-candidate/backup-20261215T083054Z)` | OK: SHA256SUMS, dump con `CREATE TABLE`, archivo WP con `wp-config.php` |
| `verify_release(/srv/bakata/current)` | OK: 934 archivos, manifest `ba9677ab...`, source `3899853` |
| `release_policy(...)` | `backward-compatible`; `/etc/bakata/migration-policy.json` 0400 root, digest ligado al manifest staged `0ed22daf…` de 6208fdd5 |

El backup se copió desde la copia programada de A3
(`/var/lib/bakata/cutover-backup/scheduled/backup-20261215T083054Z`) al
directorio que exige el ejecutor. No se modificó el backup original.

## 2. IAM aplicado

Identidad de ejecución del workflow: `BakataReleaseProductionDeploy`, ya
confiada por OIDC de GitHub con environment `production` y ref `main`.

| Rol | Cambio aplicado |
| --- | --- |
| `BakataReleaseProductionExecution` | Trust: `sts:AssumeRole` solo desde `BakataReleaseProductionDeploy`. Policy `SendOnlyReviewedProductionDocument`: `ssm:SendCommand` sobre `document/Bakata-Prod-Deploy` y `managed-instance/mi-00a0a0f9c8820db5c` |
| `BakataControlProductionDispatcher` | Trust: `sts:AssumeRole` solo desde `BakataReleaseProductionDeploy`. Conserva `ProductionDispatchCustodyOnly` sobre el latch y su historia S3 |
| `BakataReleaseProductionDeploy` | `FixedProductionDeployDocumentOnly` conserva `SendCommand` al documento y nodo, y añade `sts:AssumeRole` solo sobre los dos roles anteriores |

Verificación:

- `get-role` devuelve el principal del rol de despliegue en ambos trust.
- Simulación IAM: `sts:AssumeRole` desde el rol de despliegue a ambos roles
  `allowed`.
- Simulación de la política de envío: nodo nuevo `allowed`, nodo retirado
  `implicitDeny`, `AWS-RunShellScript` `implicitDeny`.

## 3. Evidencia de release preparada

- BPR release artifact fresco para `3899853`: run `49517530333` attempt 1,
  artifact `16867387314`, digest
  `sha256:7152ab607e5b99c3f70ac92c7b47dd0929dbc6eb5c54624ceb4fb344eb478f76`,
  expira 2026-12-22.
- Full CI de main para `3899853`: run `48444455887`, success.
- `ops-release-plan.yml` despachado para `3899853` + ese artefacto: run
  `49520194854`, success. El plan es NO-GO por diseño, pero CI/procedencia se
  validaron.

## 4. Pendiente

1. Ventana de A3 para ejecutar la transacción idempotente del ejecutor
   (`/usr/local/sbin/bakata-prod-release 3899853 <correlation>`).
2. Job de despacho en `ops-deploy.yml` que asuma los tres roles, escriba la
   reserva exacta, reserve el latch, envíe una sola vez y registre el command id.
3. Admisión de recibo autenticado: productor en host + canal S3 versionado +
   lector que solo promueva `succeeded/verified` con evidencia independiente.
4. Repetición del E2E con el release ya instalado y rollback verificado.

No se ha enviado ningún comando SSM de despliegue real en este bloque.

# Infraestructura legacy de Dev — archivo, no runbook activo

> **Producción cambió.** Los datos vigentes del servidor están en [production.md](production.md): es `bakata-prod-4gb`. `bakata-dev-2gb` fue eliminado; donde este documento lo llame producción, es historia.

> **Transición a QA + producción (2026-12-05).** `bakata-dev-2gb` conserva un nombre histórico y debe tratarse como producción por la asociación owner-approved con los dominios públicos. El único QA documentado es `bakata-qa-2gb`. No ejecutar reconstrucción/hardening Dev ni `Bakata-DeployDev`; el job `deploy_dev` se retiró de `ci.yml`, pero el rol OIDC y documento SSM siguen existiendo. No se ha verificado el estado real del host, wrappers instalados ni backup timer. Las instrucciones inferiores se conservan solo para auditoría histórica; no autorizan operaciones. Política y runbook vigentes: [`qa-production-promotion.md`](qa-production-promotion.md) y [`qa-production-release-runbook.md`](qa-production-release-runbook.md).

La topología descrita a continuación pertenece al Lightsail legacy de nombre `bakata-dev-2gb` (us-east-1a, Ubuntu 24.04, 2 GB RAM, IP observada `98.86.5.107`). No tomar estas versiones, URL o settings como un inventario actual; sólo lectura autorizada puede verificar runtime y seguridad.

## Reconstrucción histórica (archivada; NO ejecutar)

El procedimiento de 2026-11 describía Ubuntu 24.04, Docker/Compose, Nginx y
TLS, Basic Auth, UFW, SSM híbrido, swap y configuración WordPress para un host
que entonces se llamaba Dev. La descripción no ha sido contrastada con el host
actual, y ese recurso ahora debe tratarse como producción. No reutilizar estos
pasos, scripts de hardening, dominios ni valores de configuración. Se conservan
en el historial Git de este documento; no son receta de recuperación.

## Despliegue Dev antiguo (retirado; NO invocar)
`scripts/deploy-dev.sh` conserva el cuerpo histórico para auditoría, pero ahora
termina inmediatamente con código 78 y no ejecuta comandos de despliegue. No lo
instalar ni reutilizar; el wrapper que pudiera existir en un host no se
inspeccionó ni cambió. `scripts/apply-host-hardening.sh` también termina con
código 78 antes de cualquier operación: su configuración para `dev.bakata.store`
queda como historial no ejecutable porque el host se clasifica como producción.
La promoción presente solo está descrita en el
[runbook QA→producción](qa-production-release-runbook.md) y sigue bloqueada.

## Secretos y operaciones
No versionar `.env`, htpasswd, certificados, claves privadas, dumps,
activaciones SSM, `wp-config.php` ni datos de clientes. El estado de SSH,
firewall, hardening, ficheros root-only y alertas del host no se inspeccionó en
esta auditoría; los hallazgos históricos no deben interpretarse como inventario
actual. No confundir `noindex` con control de acceso.

## CD Dev mediante OIDC (job retirado; autoridad IAM residual)
La documentación histórica describe GitHub OIDC con audiencia `sts.amazonaws.com`, el documento SSM `Bakata-DeployDev` y un wrapper root. La consulta read-only actual confirmó que el rol y el documento siguen activos; `ci.yml` no solicita OIDC ni contiene `deploy_dev`. No configurar variables ni ejecutar el documento. La revocación/contención del rol es una decisión de IAM/seguridad separada y no se hizo aquí.

Los ejemplos IAM restantes no son configuración aprobada para QA/producción. No crear ni reutilizar roles desde estos ejemplos. El subject histórico solo fija el repositorio y `refs/heads/main`, no un workflow o environment. El acceso histórico a `GetCommandInvocation` es `Resource: *` dentro de `us-east-1`; revisar antes de cualquier uso futuro.

No configurar `BAKATA_DEPLOY_ROLE_ARN`, `BAKATA_MANAGED_INSTANCE_ID` ni `BAKATA_CD_ENABLED` para recuperar el flujo Dev retirado. La presencia de un wrapper instalado no lo convierte en un runbook autorizado.

## Respaldo local legacy (destino y schedule no revalidados)

El código versionado describe una captura coherente de DB/files bajo lock y un
timer diario, pero no se confirmó que los wrappers o timer estén instalados,
qué host usarían ni que sigan siendo seguros/compatibles. **No instalar,
habilitar, iniciar ni reemplazar** estos componentes desde esta guía. La
consulta actual solo verificó controles de bucket; no listó objetos ni probó
backup ni restore remoto.

El código histórico de captura pausa WordPress y vuelca DB/files bajo un lock,
pero sus supuestos de consistencia y ubicación no se verificaron. No ejecutar
ni reinstalar el wrapper root en un host activo por referencia a este
documento. `BAKATA_BACKUP_RESTORE_DRILL=1 bash scripts/test-backup-restore.sh`
es una prueba sintética local separada; no es un backup/restore del host.
Requiere Linux con Docker local, `flock` y acceso al lock canónico
`/run/lock/bakata-deploy.lock`; Windows Git Bash/MSYS y Cygwin fallan cerrado
porque sus ACL temporales y bloqueo POSIX no están verificados. CI prepara ese
lock solo en su runner descartable.

El ensayo en Docker es evidencia técnica local, no medición de Lightsail/AWS ni
de un backup externo. No hay RPO/RTO aprobados ni alerta externa confirmada; el
timer y su ejecución deben verificarse por separado con autorización. No
restaurar sobre la tienda activa.

## Disaster recovery: almacenamiento externo (inventario actual, no runbook)

La lectura AWS del 2026-12-05 confirmó versionado, cifrado SSE-S3/AES256,
bloqueo público completo y ciclo de vida `dev/` (30 días actuales, 7 días no
actuales, abort multipart a 1 día) para
`bakata-dev-backups-765761474007-us-east-1`. No se listaron objetos, policy
completa, claves, ni versiones; tampoco se confirmó el rol efectivo de escritura,
integridad de un backup, Object Lock, replicación ni capacidad de restore.
Nombre/prefijo `dev/` no prueba el entorno respaldado.

Las instrucciones antiguas de descarga, recreación de host, restauración,
recuperación de secretos o cambio DNS se retiraron de este documento porque el
destino y los datos son sensibles. No ejecutar operaciones de recuperación con
esta evidencia. La ruta segura y sus gates pendientes se describen en el
[runbook actual QA→producción](qa-production-release-runbook.md).

## Política de ejecuciones CI/CD

Foundation checks se ejecuta en pull requests cuyo destino es main y en cada push a main; no en pushes de ramas de trabajo sin PR. El job `checks` conserva su nombre y cobertura; los jobs de validación de PR cancelan sólo ejecuciones obsoletas del mismo PR. No existe job CD en `ci.yml`; BPR produce un plan-only independiente y BQI mantiene una propuesta infra no activada. No se cambia la configuración de protección de ramas desde este documento.

Dropify catalog validation mantiene los filtros de rutas y ejecución manual existentes, limita PR a main y cancela únicamente validaciones obsoletas de su propio PR. No comparte grupos con Foundation checks ni cancela ejecuciones manuales. Ningún filtro de rutas se aplica a Foundation checks. GitHub puede mostrar ejecuciones canceladas y la validación de PR no reemplaza la validación del commit integrado en main. Si se modifica un archivo de workflow, revisar los checks requeridos antes de cambiar reglas de protección; no eliminar checks para permitir una fusión.

Para cambios relacionados, crear un único árbol/commit coherente y actualizar la rama una vez; evitar pushes intermedios por archivo, especialmente con un PR abierto. Los workflows ya iniciados con configuración anterior no se cancelan retroactivamente. La reducción de ejecuciones debe observarse tras integrar la configuración en main.

## Matriz reproducible de runtime (RC, 2026-12-02)

`compose.yaml` fija MariaDB, WordPress Apache y WP-CLI por digest OCI. El digest WordPress contiene core 7.1.5 (verificado con `wp core version`); Bootstrap instala/verifica WooCommerce 11.3.1 y falla cerrado ante versiones distintas. CI fija PHP CLI por digest y Node 22.23.5 mediante `setup-node` inmutable; `qa/package-lock.json` bloquea Playwright, axe-core, Lighthouse y sus dependencias transitivas. Antes de actualizar estos pins, probar bootstrap limpio y upgrade, revisar changelog/CVEs, fijar el digest nuevo y registrar evidencia del rollback. Los tags de imágenes no se usan para el runtime base de la tienda.

Esta matriz reproduce CI/local, no QA/producción. `COMPOSE_PROJECT_NAME` separa redes/volúmenes locales; no reemplaza hosts, cuentas, secretos, backups ni IAM aislados. No hay adapter de promoción QA→producción activo. No reutilizar el rol/documento Dev ni crear infraestructura para completar una rehearsal.

# CD — Activación del destino Lightsail existente

Estado verificado 2026-12-02: main 0a7b7e8; run 46869930218, checks y deploy_dev exitosos. AWS Systems Manager devuelve Success/ResponseCode 0 para el comando d41c45c3-f363-4521-b81e-cc04b4aa3367. El nodo mi-03c850e1e5e8f0cc5 está Online y Lightsail bakata-dev-2gb está running. Bakata-DeployDev v1 está activo. El rol BakataGitHubDeployDevRole tiene trust OIDC para el repositorio y refs/heads/main, con audience sts.amazonaws.com. No se modificó AWS.

**Destino real:** la instancia actual sirve Bakatá. El nombre dev es histórico; el nuevo QA de BQI (#147) es un destino separado que aún no existe en AWS. No reutilizar este rol ni instancia para QA.

## Activación y reintento

En Settings → Secrets and variables → Actions → Variables, mantener:
- BAKATA_CD_ENABLED=true
- BAKATA_CD_REQUIRED=true
- BAKATA_DEPLOY_ROLE_ARN: ARN del rol existente BakataGitHubDeployDevRole.
- BAKATA_MANAGED_INSTANCE_ID: mi-03c850e1e5e8f0cc5.

El último despliegue confirma que estaban configuradas al momento de aquel run; este PR no cambia variables. Si se desea suspender CD automático, desactivar uno de los dos opt-ins. No introducir claves AWS permanentes.

Después de integrar este PR revisado en main:
- Push/merge a main protegido ejecuta checks y, si ambos opt-ins están activos, CD automático.
- Actions → Foundation checks → Run workflow → main → deploy_aws=true ejecuta comprobaciones completas y solicita CD manual. Sin marcarlo, es solo CI.
- Pull requests, ramas no protegidas y commits que ya no son el HEAD de main no despliegan.
- El job conserva su nombre y su grupo de concurrencia, no cancela el despliegue en ejecución.
- Una solicitud explícita de despliegue con configuración inválida falla antes de pedir un token OIDC; el destino registrado está fijado para evitar errores de entorno. Cambiarlo requiere revisión.

## Diagnóstico y límites

No repetir automáticamente SendCommand ante una respuesta incierta. Revisar el identificador SSM y reconciliar comandos en curso antes de lanzar otro. Un resultado Success con ResponseCode 0 confirma el wrapper remoto, no implica que todas las comprobaciones comerciales ni la restauración real se hayan completado. El script root instalado no se actualiza por este PR; el código versionado verifica dev.bakata.store y no implementa rollback real. Hacen falta revisión del wrapper y healthcheck de producción, y restauración ensayada antes de una migración de release.

No se sustituyen los checks originales por BTH/BCI. BTH #146 y BCI #145 aún están en revisión; coordinar #138 y regenerar el workflow sombra si corresponde. BQI #147 requiere provisionamiento, permisos y aprobación de costos aparte. No se autoriza activar QA ni publicar imágenes con este cambio.

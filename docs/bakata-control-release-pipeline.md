# BCO-04 — release preparation

First stage of Bakatá Control's pipeline. It is deliberately **plan-only**:
no AWS credentials, OIDC, SSM commands, host changes or deployment authority.
Reuses BPR's run-bound provenance validator rather than weakening or copying
its CI gate. A candidate must be a full SHA on fetched main; the newest exact
main Foundation push/manual run must pass all seven required jobs. Older
success, PR-only success, missing and skipped jobs are not accepted.

After merge, use Actions → Bakatá Control release preparation → Run workflow
on main. Choose production or qa and full candidate SHA. The JSON artifact
records target, SHA, CI run and attempt, pending requirements and NO-GO.
A successful workflow means only that the CI evidence passed, not that a
release occurred. A failing CI gate still produces a diagnostic artifact.
QA is marked paused until the owner aligns environments. Production follows
the existing reviewed operational route; no bypass of existing BPR policy.

Next: consume this plan and immutable BPR artifacts in the dashboard; attach
authenticated target-bound observations and release receipts, dedicated
environment-protected adapters, backup/restore proof, approval, lock and
rollback. Do not treat GitHub Actions status or the plan artifact as deployed
state. No physical renaming or cloud resource creation in this PR.

## BCO-04b — integración visual

El tablero consulta por separado hasta cuatro runs manuales de preparación y
cuatro de empaquetado BPR, filtrados por repositorio, workflow, main y evento.
El título estructurado identifica el SHA solicitado (distinto del SHA que
corre el workflow). El metadato del artefacto exige nombre exacto ligado al
run/attempt y distingue listado, ausente, caducado y desconocido. No descarga
ni certifica el contenido; el enlace abre evidencia en GitHub. No hay botón
que ejecute un release desde el servidor local. Los planes antiguos sin
título estructurado no se atribuyen a un candidato. Las acciones BPR existentes
siguen siendo independientes de los dos hosts. 

## BCO-05a — rehearsal de transacción

El nuevo test usa el orquestador BPR existente, archivos desechables y
DurableLeaseStore POSIX real. Copia el respaldo, verifica los bytes contra
el artefacto anterior, instala bytes del candidato y comprueba fingerprint.
Prueba éxito, fallo de smoke con restauración byte a byte, y fallo de rollback
con lease activo, staging retenido y reintento bloqueado. Los checks de
WordPress/DB son sintéticos; no hay adaptador de servidor ni endpoint de
execución. Este ensayo no certifica un backup productivo ni permite deploy.

## BCO-06a — registro operativo y diagnóstico

La observación opt-in existente lee únicamente el estado del marcador
in-progress y el SHA de last-success (directorio root-only, descriptor
sin symlinks, fichero regular root-only, 41 bytes). No lee rutas de backup,
logs privados ni secretos. QA no dispone de journal integrado. Un marcador
activo, checkout distinto o cambios rastreados impiden declarar coincidencia;
la ausencia del marcador no prueba que no existan otros procesos de release.
La evidencia caduca junto con la observación del host.

El panel añade metadatos de jobs y hasta cinco pasos fallidos por job de los
dos runs de release más recientes, limitados al intento exacto. Enlaza el log
en GitHub sin descargarlo. No hay botón de ejecución. El adaptador productivo
permanece no configurado: exige un contrato independiente de identidad,
artefacto, backup/restore, autorización, lock y rollback.

Observación 2026-12-06: SSM 91fabe6e-6677-4a62-8a34-006db4bf9663 confirmó
checkout 17e136e8, last-success 17e136e8 y ausencia de in-progress. Es una
consulta puntual del procedimiento histórico, no prueba de backup ni release
nuevo. No se modificaron servidores.

## BCO-07a — identificación del destino y reconciliación del CD legado

Inventario de lectura del 8 de diciembre de 2026 (cuenta 765761474007,
us-east-1): ambos nodos SSM Online. Producción corresponde a
`mi-03c850e1e5e8f0cc5` / `ip-172-26-1-7`; QA a
`mi-0a10430256ad6f22d` / `ip-172-26-4-126`. Los nombres lógicos no
constituyen prueba de identidad. QA permanece pausado según política del
propietario. No renombrar recursos como parte de esta etapa.

El proveedor OIDC de GitHub existe. El único documento SSM propio enumerado
fue `Bakata-DeployDev` (Command, versión 1, Active); el rol legado
`BakataGitHubDeployDevRole` mantiene trust del repositorio en main y una
política inline que permite SendCommand a dicho documento **y al nodo
productivo actual**. No tiene políticas administradas adjuntas. No debe
reactivarse el antiguo workflow Dev. Reconciliar esta autoridad antes de
habilitar otra ruta de despliegue; no revocarla sin revisar dependencias y
obtener autorización específica. La presencia de permisos no prueba que
un despliegue haya ocurrido ni que el ejecutable del documento siga siendo
el correcto.

El plan BCO incorpora bindings candidatos de cuenta/región/host/SSM,
excluye explícitamente la ruta Dev y registra como pendientes la protección
del environment, la identidad del job y la reconciliación del rol legado.
Sigue NO-GO incluso con CI verde. No se han verificado las reglas efectivas
de environment de GitHub: la API disponible no admite esa consulta.

Próximo contrato: recepción de artefacto de procedencia verificada, identidad
del destino comprobada de forma independiente, autorización de instalación,
lock compartido, comprobaciones de salud y rollback. El adaptador solo podrá
aceptar operaciones específicas de release revisadas; no es un canal de
shell arbitrario, administración de credenciales ni alternativa para ejecutar
acciones bloqueadas por otros controles. Esta etapa no concede OIDC,
no crea documentos SSM ni roles y no ejecuta despliegues.

## BCO-07b — recepción del artefacto BPR

La preparación en main admite opcionalmente el par publisher_run y publisher_attempt. El plan consulta el publisher y job exactos, exige éxito y main, selecciona un único artefacto no caducado para el SHA solicitado, limita tamaño, descarga por API autenticada y reutiliza verify_bundle. Reconsulta el CI exacto y rechaza discrepancias entre el recibo y el plan. Solo conserva el recibo, no extrae ni instala el paquete. Un recibo válido sigue siendo NO-GO, y QA sigue pausado. El verificador aplica al artefacto BPR existente, no al ZIP del censo: este requiere un contrato de admisión separado. No se concede OIDC ni permiso de despliegue.

## BCO-07c — admisión de Intelligence census

El plan acepta `component=intelligence-census`, con el run/attempt de Foundation main exacto para el SHA candidato (no el publisher BPR). Exige el artefacto del job paralelo `offline_contracts`, repositorio y head main exactos, digest externo obligatorio, ZIP con solo los dos miembros previstos, recibo inactivo y verificación de contenido contra el árbol Git mediante el verificador de empaquetado revisado en main. Reconsulta CI después de verificar. No extrae ni instala archivos. Rechaza los artefactos PR, incluso con checks verdes. Depende de que #289 y su verificador estén en main; si falta, bloquea. El plan sigue NO-GO y no habilita captura, OIDC ni instalación.

## BCO-07d — identidad candidata de preflight

Propuesta offline de dos identidades OIDC distintas, sujetas a los environments existentes en el contrato BCI. Solo inventario de instancias gestionadas SSM en us-east-1; DescribeInstanceInformation requiere recurso `*`, por lo que no se afirma aislamiento de lectura entre hosts a nivel IAM. El binding de instancia es un filtro de aplicación, no una barrera IAM. Sesión solicitada de 900 segundos (no un límite de MaxSessionDuration de IAM). No SendCommand, acceso a secretos, escritura S3, administración IAM ni permisos para instalar. El plan muestra candidato, no prueba de provisionamiento. Las pruebas rechazan deriva de permisos, trust, región y destino. Antes de provisionar: verificar protección efectiva de environments y main, claims de token sin exponerlo, revisión IAM y reconciliación del rol legado. QA sigue pausado. No se modifican workflows privilegiados ni recursos AWS. La ejecución de releases necesita un contrato y aprobación independientes; no se utilizará esta propuesta para eludir restricciones de herramientas.

## BCO-07e — rehearsal de versiones y lock real

Amplía el ensayo BCO-05a sobre el mismo orquestador BPR y DurableLeaseStore. El fixture POSIX aislado guarda versiones inmutables identificadas por digest, cambia un pointer de texto mediante replace atómico y fsync, conserva los bytes previos y un archivo ajeno, y verifica lock flock no bloqueante. Cuatro escenarios: promoción, concurrencia rechazada, rollback exacto y rollback incierto con journal activo y staging retenido. No instala código real ni prueba servicios comerciales: los checks de salud siguen sintéticos. No hay CLI productivo ni operaciones AWS. La admisión del ZIP census todavía es independiente del ensayo BPR; requiere contrato específico de instalación y verificación en un entorno autorizado.

## BCO-07f — observación de release en Control

El colector slow consulta el último run Foundation main y un inventario acotado de su artefacto census exacto. No descarga ZIP, no concede permisos GitHub y no usa PR como evidencia productiva. La vista distingue listado, ausente, caducado y desconocido; si la API no permite la consulta, queda desconocido. El panel muestra el marcador histórico existente cuando hay evidencia fresca y declara explícitamente que instalación y rollback del nuevo controlador siguen sin recibo operativo. El marcador no acredita un lock global. Se actualiza el template generado del colector sin crear nuevos recursos ni modificar los intervalos. No hay ejecución, publicación del portal ni cambio AWS en este PR.

## BCO-08a — auditoría operativa de cutover (2026-12-08)

Lectura directa de GitHub y AWS, sin cambios de configuración:

- Repositorio público activo, ID 1472601840, propietario ID 306037785. Rama principal main protegida; el endpoint de rama devuelve required_status_checks con contexto checks y app 15368, enforcement_level everyone. El endpoint de protección detallada devuelve HTTP 403. No certifica revisores, reglas de environments, aprobación independiente ni todas las excepciones de administración.
- IAM: el proveedor OIDC token.actions.githubusercontent.com tiene audiencia sts.amazonaws.com. BakataGitHubDeployDevRole mantiene MaxSessionDuration=3600 y LastUsedDate 2026-12-05T16:08:16Z en us-east-1. Bakata-DeployDev sigue Active, versión 1, propietario de la cuenta esperada.
- SSM ListCommands filtrado por documento, nodo productivo y fecha inicial 2026-12-02T00:00:00Z, sin paginación pendiente: dos comandos Success, 2026-12-02T11:26:36.545Z y 2026-12-05T16:07:59.163Z. Último ID 589971d0-2343-405f-918a-c351312fb7fd. La coincidencia temporal con LastUsedDate es evidencia de actividad reciente, no atribución concluyente a una identidad específica ni prueba de un release vigente. No se inspeccionaron parámetros ni logs privados.
- Inventario de paths de workflows disponible, pero el escaneo completo de dependencias del rol legado no concluyó por límite de llamadas. No se declara ausencia de consumidores.

Decisión: NO-GO para cutover. El rol legado no puede considerarse abandonado. Antes de habilitar otro escritor se necesita completar el inventario de dependencias, verificar las reglas efectivas de environments, confirmar la autoridad del operador, aprobar la transición del mecanismo anterior y verificar el adaptador y rollback real. No se revoca ni amplía ninguna política IAM. El preflight candidato sigue siendo solo lectura; no es una autorización de despliegue. El CI verde del PR no reemplaza la revisión ni el CI exacto de main. Esta evidencia es una observación puntual, no un recibo de autorización reutilizable.

## BCO-08b — dependencia y atribución del mecanismo legado

Se completó el escaneo de los 37 archivos de workflows del árbol 18f17c23, sin referencias literales al rol, documento, ejecutable ni identificadores Dev retirados. CloudTrail LookupEvents para SendCommand, 2026-12-05 16:00–16:15 UTC, devolvió el evento 4eb2d7b0-6690-4164-935e-f093f11527f2 (16:07:59Z), documento Bakata-DeployDev, identidad AssumedRole con sessionIssuer BakataGitHubDeployDevRole, sin error informado. Esto confirma el uso del rol legado, no identifica el workflow invocador ni certifica el estado de la aplicación. El CI BCI rechaza ahora referencias literales a la ruta Dev en workflows y acciones locales, sin ampliar permisos. La prueba no descarta referencias indirectas, variables externas, consumidores históricos ni sesiones activas. El rol sigue sin cambios; NO-GO hasta confirmar protecciones y transición aprobada.

## BCO-08e — trust OIDC reforzado (2026-12-08)

La captura del propietario confirma production guardado con main como única rama, revisión requerida por donardi-1997, autoaprobación y bypass administrativo deshabilitados, sin secretos. La propuesta offline añade StringEquals de ref=refs/heads/main y environment exacto a sub inmutable y aud=sts.amazonaws.com. AWS IAM Access Analyzer ValidatePolicy del trust corregido de ambos entornos: cero errores, cero advertencias; solo sugerencia CONFIRM_AUDIENCE_CLAIM_TYPE (se usa StringEquals sin calificadores). La política de permisos sin cambios tuvo cero hallazgos y simulación de solo lectura regional; no se confunde esa simulación con validación del token real. Pruebas negativas rechazan ausencia de ref, otra rama u otro environment. Referencia: https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_iam-condition-keys.html. No se crea ningún rol, no se amplían permisos, no se modifica OIDC del repositorio. La protección visual no verifica la identidad efectiva del solicitante ni la separación de revisores. Sigue pendiente una prueba de identidad independiente, sin permisos de ejecución. No usar otro canal para operaciones restringidas.

## BCO-08g — operador único (decisión del propietario, 2026-12-08)

Esta decisión sustituye el requisito organizativo de dos personas de las notas anteriores. El propietario informa haber desactivado Prevent self-review; sigue requerido donardi-1997, main exacta y bypass administrativo desactivado. Se distingue aprobación explícita de una separación humana independiente: esta última no se exige durante la etapa unipersonal. La declaración no constituye evidencia de la configuración guardada ni autorización de una instalación concreta. Se mantienen CI, procedencia, permisos mínimos, backup, rollback, registro y restricciones de herramientas. El contrato offline conserva live_protection_verified=false.

El workflow existente admite un ensayo opcional de aprobación, solo manual en main, target production y tras preparar el plan. El job utiliza environment production, permissions vacíos, no checkout, no credenciales AWS ni OIDC, y escribe un resumen explícitamente no autorizante. Llegar al job no acredita por sí solo quién aprobó ni que las reglas estén vigentes: revisar el historial de aprobación en GitHub. No prueba el token OIDC ni ejecuta instalaciones. QA no entra al ensayo. El conector no permite dispatch: el ensayo no se ha ejecutado. No se provisionan roles ni se modifica AWS. No usar este ensayo para eludir restricciones de otras operaciones.

## BCO-10c — solicitud explícita única (decisión del propietario, 2026-12-08)

Sustituye la política organizativa de BCO-08g únicamente como contrato candidato de planificación BCO. El propietario acepta eliminar Required reviewers para el futuro CD bajo demanda: la solicitud explícita de un release concreto sustituye la segunda aprobación humana. La decisión de integrar código no equivale por sí misma a esa solicitud. El contrato identifica al propietario, exige evento manual workflow_dispatch y main, prohíbe bypass administrativo y conserva live_protection_verified=false. No autoriza ejecución; el plan continúa NO-GO, incluso con CI y artefacto válidos. No se ha verificado la configuración efectiva posterior al cambio del propietario.

Se conservan CI exacto, procedencia, artefacto inmutable, destino, permisos mínimos, respaldo/restauración, lock, validaciones de salud, recuperación y trazabilidad. QA sigue pausado. Los requisitos BCI/BPR para otros workflows privilegiados o promociones existentes no se modifican ni se declaran satisfechos; cualquier incompatibilidad debe resolverse mediante revisión separada antes de activar un nuevo canal. El ensayo anterior 48056323752 verificó una aprobación manual con la política anterior, no la configuración actual; el job opcional existente solo prueba que llegó al entorno, no que hubo aprobación ni autoridad de despliegue. No se añaden permisos, workflows ejecutores, recursos IAM ni rutas alternativas para operaciones restringidas.

# BCO-04 — release preparation

> Estado 2026-12-15: PROD es `bakata-prod-4gb` (SSM `mi-00a0a0f9c8820db5c`) y
> TEST no está aprovisionado. Las referencias a `bakata-prod-2gb` y
> `bakata-qa-2gb` en este documento son históricas. Inventario vigente:
> `docs/bakata-control-postmigration-4gb-2026-12-15.md`.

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


## BCO-09a — destinos independientes y centro de despliegues

Decisión del propietario: main es la fuente común; producción y QA son
opciones independientes, sin tránsito obligatorio por QA. Dev podrá ser
un tercer destino futuro, con identidad y contrato propios, no la antigua
ruta Dev. QA sigue pausado hasta decisión de habilitación. Esta decisión
fija el modelo objetivo; no sustituye todavía los gates operativos BPR
vigentes que exigen QA previo, ni autoriza una instalación. Antes de activar
el motor directo a producción se debe revisar explícitamente ese contrato,
conservar sus controles de CI exacto, procedencia, backup/restore, lock,
autorización, smoke y rollback, y definir pruebas adecuadas al destino.

El portal de solo lectura presenta sección Despliegues con dos tarjetas
independientes, último SHA de main observado, checkout productivo observado
(no recibo de instalación), comparación y CI más reciente solo cuando
coinciden SHA, evento push/manual y metadatos run/attempt. No usa éxito
histórico o PR para inferir elegibilidad. QA no tiene observación de checkout.
Dev se menciona como futuro, no como destino seleccionable. Ambos botones
por destino están deshabilitados; no tienen handlers de ejecución. Se reutiliza
GET /api/overview y sus límites de frescura; no hay nuevas rutas, IAM, SSM,
permisos GitHub ni cambios de infraestructura. La prueba de navegador cubre
estado inicial, PR-only CI, evidencias caducadas, error y logout.

## BCO-10a — contrato directo desde main (solo preparación)

Producción y QA seleccionables de forma independiente, Dev futuro excluido.
La ruta BPR v2 QA→production se conserva sin cambios de comportamiento;
no se fabrican recibos QA. El nuevo esquema bakata-bco-direct-release-v1
reutiliza la validación estructural de artefactos, ventanas, preflight,
restore, rollback y smoke. Fija source refs/heads/main, SHA completo,
identidad candidata del destino (digest cuenta/región/ambiente/nodo SSM),
run/attempt de Foundation y digest del recibo del verificador BPR. Solo
store.zip first-party; census conserva su contrato de admisión separado.
Los tests de aceptación previos se harán en candidato desechable aislado,
con bytes exactos y runtime compatible con el destino, sin requerir QA vivo.
Su evidencia queda ligada a target, digest del conjunto y evidencia smoke.
Los gates incluyen autorización de propietario y destino, seguridad, lock
durable, recuperación y reconciliación de autoridad histórica. No se permite
Dev ni sustituir el destino después de preparar un packet.

El validador directo recibe observaciones de CI/recibo y comprueba estructura
y binding; no autentica diccionarios, ni verifica archivos reales, identidad
humana, locks o resultados de runtime. Un packet estructuralmente correcto
sigue NO-GO (direct-executor-not-implemented); QA conserva su pausa. La
preparación existente expone los requisitos candidatos en direct_store_contract,
no invoca el validador como gate operativo. El futuro motor debe recuperar
provenance autenticada, verificar los bytes/evidencias y estado bajo lock,
obtener aprobación específica y ejecutar smoke post-deploy/rollback real.
No se altera ningún workflow privilegiado, IAM, SSM o servidor. No se reutiliza
el adapter BPR v2 con un packet directo. Pruebas offline cubren ambos destinos,
Dev, cruces de target, CI/recibo alterado, gates, aceptación y compatibilidad v2.

## BCO-10b — selector local de versiones observadas

El portal permite seleccionar el SHA actual observado de main o un SHA de
la muestra acotada de Foundation (solo push/manual, metadatos run/attempt),
con deduplicación por run/attempt más reciente observado. No es una lista
exhaustiva de commits elegibles ni prueba de ancestry histórica; el preparador
autenticado sigue siendo obligatorio. Ambos destinos usan el mismo SHA
seleccionado, nunca se instala automáticamente. La selección permanece solo
en memoria durante la sesión, se conserva si sigue en la muestra y se borra
si desaparece o caduca, falla el inventario o termina la sesión. Se recalcula
la frescura al volver a la página y en el sondeo periódico.

Muestra el estado del inventario census únicamente cuando coincide el SHA.
El inventario BPR de tienda aún no existe en el portal: se declara sin
verificar y se enlaza el workflow de empaquetado, no se deduce del CI.
La consulta de artifacts de tienda queda para BCO-10c. No hay nuevos endpoints,
permisos, collector, dispatch, aprobación ni ejecución. Los cuatro botones
siguen deshabilitados; QA sigue pausado y Dev excluido. Pruebas browser cubren
selección histórica fallida, conservación durante refresh, evidencia por SHA,
PR-only CI, caducidad y limpieza.

## BCO-10c — inventario acotado de paquetes de tienda

El collector slow observa hasta dos ejecuciones del publisher BPR en main,
solo workflow_dispatch del repositorio fijo y título estructurado exacto.
Distingue SHA solicitado del SHA del builder; liga nombre, run/attempt,
repositorio, rama e identidad del builder al metadato de artifact. Consulta
hasta dos listados completos acotados; un error queda desconocido. No
se descarga ZIP ni se comprueba su contenido. SHA-256 mostrado es el digest
externo del contenedor GitHub, no el del ZIP interno ni prueba de procedencia.
El portal sanea la muestra, reevalúa caducidad, muestra solo filas del SHA
seleccionado y no interpreta ausencia en la muestra como ausencia global.
Conserva GET de solo lectura, sin nuevos permisos, rutas o schedulers.
El template generado del collector se actualiza; publicación y despliegue
cloud pendientes de CI/revisión. BCO-10d deberá integrar el recibo autenticado
de preparación, no confiar en este inventario para habilitar el motor.

## BCO-10d — preparación fijada al artefacto seleccionado

El portal genera instrucciones manuales de preparación por destino para un
SHA con CI observado exitoso y paquete listado no caducado. Si hay varios
paquetes, se selecciona explícitamente uno; no se sustituye el paquete al
caducar o desaparecer. Las instrucciones se borran con evidencia inválida,
selección diferente o sesión terminada. Solo se muestran comandos para el
workflow existente de preparación (no dispatch automático ni despliegue).
QA puede preparar un plan, pero conserva NO-GO operativo.

El workflow acepta opcionalmente el par expected_artifact_id y
expected_github_digest, solo store con run/attempt exactos. El preparador
comprueba ID y digest externos contra API autenticada antes de descargar,
recalcula SHA-256 de los bytes y exige que el recibo del verificador coincida.
Conserva la validación previa de main, CI exacto, job y manifiesto interno.
Emite binding canónico no autorizante de SHA, target digest, run/attempt CI,
publisher, ID/digest y digest de recibo. No es firma, aprobación ni lease;
requiere verificación de nuevo antes de uso operativo. Los consumidores
manuales antiguos sin pin siguen siendo plan-only. Sin IAM, SSM, portal
write API, dispatch automático, credenciales nuevas o despliegue. La UI
solo presenta comandos; no se presenta un recibo real hasta ejecutar el
workflow autenticado y revisar su artefacto de salida.

## BCO-11a — núcleo transaccional de despliegue directo

Se extrae la primitiva interna de transacción BPR sin cambiar la validación
pública v2 ni el orden de sus operaciones. La ruta directa valida su propio
manifest y el binding de preparación BCO-10d, sin fabricar evidencia de QA.
La única integración nueva es rehearse(), sin CLI ni adapter inyectable:
crea su propio directorio temporal y usa archivos desechables, staging
privado, lock POSIX, backup y restore de bytes, switch atómico, smoke
sintético y journal durable. Simula fallo de backup, lock ocupado, switch
parcial, smoke y rollback ambiguo. Reporta estado observado del lease y
staging antes de eliminar el entorno temporal; no prueba persistencia de un
servidor real. Nunca retorna autorización ni instalación real. QA sigue
pausado y Dev excluido. Los diccionarios son fixtures/observaciones, no
aprobación autenticada. No se toca AWS ni se habilita ejecución directa.
BCO-11b requiere preflight real read-only, adapter con identidad y paths
fijos, backup de aplicación/datos verificable y pruebas runtime aisladas;
se mantiene NO-GO hasta aprobación, autoridad efectiva y recuperación.

## BCO-11c — recuperación con dos instancias (2026-12-08)

El propietario eliminó la instancia física bakata-dev-2gb. Inventario AWS
confirma únicamente bakata-prod-2gb y bakata-qa-2gb. La IP histórica
98.86.5.107 se reasoció a producción (operaciones Lightsail
8b060d97-3830-4ab8-af19-09701b22fbd1 y dbd4f0e2-5996-46ab-afcf-7e38793c9e4f,
Succeeded; readback independiente). Puertos 80/443 cerrados; no prueba de
servicio público. El registro BCO se actualiza a mi-071156ed6317fad48,
ip-172-26-0-229 y ARN de instancia 217479b8-64a9-4899-bc8e-15972f14a381.
El digest anterior no es reutilizable. La propuesta OIDC sigue sin
aprovisionar, producción not-configured, QA paused, NO-GO para despliegue.
El nombre de recurso de la IP bakata-dev-ip se conserva deliberadamente.
No se revive el destino eliminado ni se reaprovecha el documento legado.
El nuevo procedimiento se describe en docs/prod-recovery-two-environments.md.

## BCO-10c — política de solicitud explícita única (aclaración independiente del inventario) (decisión del propietario, 2026-12-08)

Sustituye la política organizativa de BCO-08g únicamente como contrato candidato de planificación BCO. El propietario acepta eliminar Required reviewers para el futuro CD bajo demanda: la solicitud explícita de un release concreto sustituye la segunda aprobación humana. La decisión de integrar código no equivale por sí misma a esa solicitud. El contrato identifica al propietario, exige evento manual workflow_dispatch y main, prohíbe bypass administrativo y conserva live_protection_verified=false. No autoriza ejecución; el plan continúa NO-GO, incluso con CI y artefacto válidos. No se ha verificado la configuración efectiva posterior al cambio del propietario.

Se conservan CI exacto, procedencia, artefacto inmutable, destino, permisos mínimos, respaldo/restauración, lock, validaciones de salud, recuperación y trazabilidad. QA sigue pausado. Los requisitos BCI/BPR para otros workflows privilegiados o promociones existentes no se modifican ni se declaran satisfechos; cualquier incompatibilidad debe resolverse mediante revisión separada antes de activar un nuevo canal. El ensayo anterior 48056323752 verificó una aprobación manual con la política anterior, no la configuración actual; el job opcional existente solo prueba que llegó al entorno, no que hubo aprobación ni autoridad de despliegue. No se añaden permisos, workflows ejecutores, recursos IAM ni rutas alternativas para operaciones restringidas.

Reconciliación posterior con BCO-10a/10d y BCO-11a/12: el modo candidato describe el canal manual de GitHub Actions, no acredita que una sesión Cognito o un botón del portal sea una solicitud autenticada equivalente. El gate human_approval del contrato directo sigue vigente; debe vincularse al acto explícito del propietario, SHA, artefacto y destino, mediante revisión separada del ejecutor. No se cambia el estado de deploy_enabled, las protecciones activas ni los gates existentes.

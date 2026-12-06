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

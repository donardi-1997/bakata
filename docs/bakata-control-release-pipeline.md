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

# Matriz de dependencias de identidad — migración PROD 4 GB

Base: `main` en `6208fdd545bdccf118fac6d8af4f26dd0c843a66` (2026-12-12).
Cuenta `765761474007`, región `us-east-1`.

Este documento es inventario y contrato de revisión. No autoriza cambios en
AWS ni en producción. La única autoridad de ejecución es Sol y los registros de
GitHub siguen siendo obligatorios.

## Identidades fijadas

| Campo | Origen (backup existente) | Destino (migración) |
|---|---|---|
| candidate | `bakata-prod-2gb` | `bakata-prod-4gb` |
| hostname | `ip-172-26-0-229` | `ip-172-26-7-217` |
| IPv4 privada | `172.26.0.229` | `172.26.7.217` |
| managed node SSM | `mi-071156ed6317fad48` | `mi-00a0a0f9c8820db5c` |

Reglas del contrato:

- Una fila es un tuple completo. Nunca se combinan campos de filas distintas.
- Solo coincidencia exacta: sin prefijos, sin DNS, sin fallback histórico.
- Un backup de origen se puede restaurar en destino. Un backup de destino no
  se restaura en origen: movería evidencia hacia atrás.
- Las identidades, certificados y claves privadas **no se copian**. Se
  re-emiten o re-provisionan en destino con los procedimientos aprobados.
- Un recibo v1 (sin host de restore) solo es válido para origen. v2 nombra
  origen, destino y hostname del restore, y se valida en pareja.

## Inventario medido

`git grep` de las tres literales de origen en `6208fdd5`: **191 ocurrencias
en 70 archivos rastreados**, de las cuales **51 archivos son código o
configuración productiva** (`scripts/`, `infra/`, `services/`); el resto son
tests y documentación.

Antes de este bloque no existía **ninguna** ocurrencia de la identidad destino
en el repo. Tras este bloque, la identidad destino aparece solo en el registro
fijado, el drill/consumidores adaptados y sus tests.

## Control

| Área | Archivos principales | Acoplamiento | Acción requerida |
|---|---|---|---|
| Target registry | `scripts/bakata_ops_targets.py`, `bakata_ops_inventory.py`, `bakata_ops_dashboard.py`, `qa/ops-control-portal.mjs` | Nombre Lightsail, ARN, IP privada, managed node y hostname de producción | Re-emitir el target destino completo y actualizar tests de portal/dashboard. No editar el ARN histórico como si fuera el mismo recurso. |
| Host evidence | `infra/ops-control/host_observer.py`, `candidate_host_observer.py`, `candidate-host-evidence-binding.json`, `collectors-template.json`, `bakata-composite-runtime-v1.json` | `SOURCE` STS, `HOSTNAME`, association SSM, condición IAM `aws:userid` | Nueva asociación y confianza IAM para el managed node destino. No ampliar la condición a dos nodos: reemplazar con readback. |
| Backups | `infra/ops-control/candidate-backup-storage.json`, `backup_receipts.py`, `scripts/candidate_backup_evidence.py`, `candidate_remote_s3.py`, `bakata_candidate_backup_restore_drill.py` | Candidate productor, managed node origen, recibos v1 exactos | Drill adaptado a v2. El binding de storage se re-emite para destino; el bucket S3 es de cuenta y no se copia. |
| Preflight | Target registry (`preflight_role`), `scripts/bakata_ops_release.py`, `test_bakata_control_portal_preflight.py` | El rol de preflight se resuelve desde el target de producción | Debe apuntar a destino junto con el registry; no crear un segundo target ambiguo. |
| Dispatcher | `infra/iam/bakata-prod-dispatcher.proposed.json`, `bakata-prod-execution.proposed.json`, `bakata-release-identity.proposed.json`, `prod-deploy-adapter-binding.json` | Managed node, recurso SSM, condiciones de confianza y ARN de ejecución | Revisar política propuesta contra el nodo destino; no asumir el rol ni copiar credenciales. |
| RC / ledger | `infra/ops-control/release_ledger.py` (`PROD_NODE`, `PROD_BINDING`), `bakata-composite-runtime-v1.json` | Nodo productor admitido en recibos de release | Re-bindear al nodo destino después del registro SSM y mantener `activation` bloqueada hasta readback verificado. |

## Intelligence

| Área | Archivos principales | Acoplamiento | Acción requerida |
|---|---|---|---|
| SQLite durable | `services/intelligence/intelligence/catalog_census_coordinator.py`, `boot_receipt.py`, `boot_preflight.py`, `storage.py`, `*_history.py`, `*_ledger.py` | Rutas bajo `/var/lib/bakata-research`; `journal_mode=delete` | Detener writers, copiar SQLite consistente (sin `-wal`/`-shm`), verificar integridad. Los datos son locales al host; no hay identidad embebida que justifique copiar PKI. |
| Boot / admisión | `production_host.py`, `boot_preflight.py`, `research_live_census_boot.py`, `test_production_host.py`, `test_boot_preflight.py` | Registro root-only `/etc/bakata/research/production-host.json` con hostname, IP, instance id, managed node | Emitir una admisión nueva para destino y archivar la anterior con `store(..., replace=True)`. No copiar el registro. `production_host.py` ya falla cerrado sin hostname hardcodeado. |
| PKI | `catalog_census_runtime.py` (`CONTROL_PKI`), `research_worker_aws_bootstrap.py`, `/run/bakata-worker-pki` | Certificados y claves ligados al host/CA | Re-emitir en destino. Nunca copiar claves privadas ni el paquete PKI. |
| RolesAnywhere | `research_reader_identity.py`, `infra/research-worker/*.template.json`, `research_reader_stop_watchdog.py` | ARN de trust anchor y profile son de cuenta, no de host | Sin cambio de trust anchor por el move. Certificado nuevo en destino; profile/trust anchor siguen deshabilitados hasta cumplir gates. |
| Watchdog | `research_watchdog.py`, `research_reader_stop_watchdog.py`, `infra/research-worker/reader-stop-watchdog.template.json` | Scheduler y roles de cuenta; no fija hostname | Re-apuntar solo tras cutover y con el watchdog deshabilitado. No reanudar sesiones detenidas. |
| Egress | `research_live_egress*.py`, `catalog_census_runtime.py`, `services/commerce-proxy/*` | Binding de egress y certificados por host | Re-provisionar identidad de egress en destino; no copiar certificados. Validar `network none` en restore y el proxy por separado. |

## Cambios de este bloque

1. `scripts/bakata_candidate_identity.py`: registro único con las dos filas y
   validación de pareja origen/destino.
2. `scripts/bakata_candidate_backup_restore_drill.py`: acepta solo origen o
   destino exactos, valida el productor del backup y escribe recibo v2 con
   `source_candidate`, `restore_candidate` y `restore_hostname`. Conserva
   euid 0, lock, hashes, `--network none`, sin runtime WordPress y con stdout
   SQL suprimido. El recibo del origen es histórico e inmutable: el destino
   escribe `restore-drill-receipt.destination.json`, nunca el mismo nombre.
   El MariaDB desechable arranca con `--event-scheduler=OFF` y se verifica
   `@@event_scheduler=OFF` antes y después de importar, para que rutinas o
   eventos del dump no se ejecuten aunque no haya red.
3. `candidate_backup_evidence.py`, `candidate_remote_s3.py` y
   `infra/ops-control/backup_receipts.py`: v1 legado solo origen; v2 validado
   en pareja. Además `source_candidate` debe ser exactamente el `candidate`
   del backup, y el nombre del recibo fija el único host que pudo escribirlo:
   un PASS viejo del origen no se acepta como PASS nuevo del destino. Sin
   campos libres.
4. `services/commerce-proxy/gateway.py`: `faulthandler.register` solo se llama
   si existe (POSIX). Corrige el único fallo de BCI fast en Windows.
5. Tests: `test_bci_candidate_identity.py`, `test_bci_restore_drill_contract.py`
   (metadata de root/lock/archivos, hashes, recibo existente, `network none`,
   eventos OFF y binding cruzado) y casos v2/legado en las suites de backups.
   La clase de integración del drill corre como root POSIX; se validó en WSL.

## Paquete mínimo de la ruta restore

Cierre estático de imports locales desde
`scripts/bakata_candidate_backup_restore_drill.py` (10 módulos):

```
bakata_candidate_backup
bakata_candidate_backup_restore_drill
bakata_candidate_identity
bakata_candidate_restore_contract
bakata_candidate_runtime_layer
bakata_candidate_wp_drill
bakata_prod_upstream
bakata_release_mounts
bpr_qa_artifact
bpr_qa_rehearsal
```

`bpr_qa_artifact` y `bpr_qa_rehearsal` se importan dentro de funciones de
`bakata_candidate_wp_drill.verify_source`, que el restore aislado no invoca;
si el paquete debe cubrir solo restore, pueden excluirse con revisión
explícita. Los demás son imports de módulo o de la cadena de backup.

No se activa C1, no se toca IAM, no se despacha nada a AWS y no se copian
identidades ni PKI.

## Agrupación propuesta para PR

- **PR-A (este bloque)**: registro de identidad, drill v2, consumidores,
  portabilidad del proxy y tests.
- **PR-B (operador)**: re-binding de Control (targets, evidencia, dispatcher,
  RC/ledger) con readback de AWS.
- **PR-C (operador)**: admisión Intelligence destino, re-emisión PKI/egress y
  migración de SQLite durable.
- **PR-D (docs)**: runbooks y esta matriz actualizados tras cada readback.

## Validación

- `python scripts/bci.py fast` en este worktree: **56 pass, 5 skip, 0 fail**.
- Suites focalizadas de identidad, backups, recibos y commerce proxy: OK.
- Contrato POSIX del drill en WSL como root: **17 tests OK**, incluida la
  ejecución de `drill()` con filesystem real y restores Docker simulados.
- Full CI: pendiente para el SHA exacto del bloque antes de integrar. No se
  despacha desde esta sesión porque implica una operación remota y la
  autoridad de ejecución es Sol.

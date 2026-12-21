# Expediente maestro — PROD deploy sin SSM (Host Agent + Control)

Actualizado: 2026-12-18 (UTC-5). Fuente de verdad: `origin/main` y evidencia de comandos.

## Alcance

Desplegar un commit de main a PROD de forma segura, verificable y reversible vía
Host Agent, sin usar AWS SSM como mecanismo de despliegue. BAB, BBR y demás
frentes quedan fuera de alcance.

## Estado verificado

- `origin/main` = `efe974ef45acd0c8ab30bf7bdf20f7728a157f4c` (PR #816, media v3.5).
- Full CI del SHA `efe974ef`: TODOS los check-runs en `success` (`checks`, lanes
  browser/store/backup/offline/intelligence) y nightly extendido `success`.
  → El SHA actual de main ya cuenta con Full CI aprobado.
- Checkout principal: `C:\Users\25fel\Documents\Bakata` con
  `core.bare=true` y `core.worktree=/mnt/c/...` heredado de WSL. NO modificar
  hasta diagnosticarlo. Worktrees sanos disponibles para trabajar.
- Entorno local: Docker daemon DETENIDO; AWS CLI presente pero SSO EXPIRADO
  (`aws sts get-caller-identity` falla). WSL Ubuntu-24.04 disponible.
  Estos dos bloqueos impiden ejecución real de infraestructura hasta que el
  operador reautentique SSO y arranque Docker.
- Host Agent: código existente en `infra/host-agent/` dentro de main
  (poll/claim/envelope/identity/receipt/signer/systemd, docs
  `host-agent-ed25519-contract.md`, `host-agent-operations-runbook.md`,
  `host-agent-signer-accreditation.md`).
- Gen15/Gen16: expedientes en main (`docs/bakata-gen15-recovery-iam.md`,
  `docs/bakata-gen16-extraordinary-succession.md`,
  `docs/bakata-prod-dispatch-latch.md`). Sucesión Gen16 = implementación
  offline; la ejecución material del CAS no estaba autorizada.
- Control Bakatá: código y runbook en main/PRs; por auditar en detalle.
- Auditoría PROD (subagente ses_d78fba228ffekh7HNpdvQIQOo3) concluida:
  latch Gen15 `command-recorded` con comando conocido; última generación con
  éxito verificado Gen14 (intacta, `current`); Gen16 NO reservada. Deploy a
  PROD = NO-GO hoy. Camino corto = sucesión extraordinaria Gen16 (la PNE
  ordinaria no puede cerrar con baseline irreconstruible), pero exige
  credencial SSO, pines L15/C15, claves Ed25519, cercado IAM y CAS
  autorizado. Ramas: #811/#812/#813/#814 ya MERGED en main;
  integration/gen15-consolidated-20261216 es histórica/obsoleta (no integrar).
- Perfil AWS local: solo `bakata` (region us-east-1), SSO expirado.
- Entorno GitHub `production`: solo branch_policy; SIN required reviewers ni
  prevent self-review (brecha de autorización para despliegues).

## Política de escalamiento vigente (noche)

0 SubQ (habitual) → 1 SubQ Max (diagnóstico) → 2 Sol Medium → 3 Sol High →
4 Claude Sonnet → 5 Sol Extra High → 6 Claude Opus → 7 Ardi (autorizaciones).
Máximo un subagente de pago simultáneo; reserva ≥50% de Claude para el cierre.
No usar MiMo, Ember, DeepSeek, OpenCode Go, BAB ni BBR. En esta sesión los
subagentes nativos disponibles son `explore` y `general`; no se fijan IDs de
modelo no verificados.

### Consolidado Host Agent (main efe974ef)

- Existe en main: poll/slot, claim create-only, anti-replay con high-water
  epoch/secuencia, custodia, recibos create-only (`deployment_verified=false`),
  `release.stage` offline. 381 tests OK (35 skips POSIX-only).
- P0: `release.install` inexistente en todos los refs; sin escritor
  Control-side de slot/aprobaciones; identidad viva (PKI/anchor/signer)
  sin aprovisionar; broker STS solo en rama (7b71a1b3, 95 tests, NO-GO,
  dictamen detenido); acto del propietario no autenticado (verificador
  Ed25519 en b3c4a1bc, 41 tests, sin integrar; D-E1…D-E7 abiertas);
  ventana viva A-0/A-2/A-5/A-11/A-12 no ejecutada.
- Ramas reutilizables: `feat/host-agent-package` 54dab5bd (68 tests OK,
  instalador inerte reproducible) y `coordination/ha-pull-a2c9b721`
  8e4aff9e (expediente GO/NO-GO + fix HA-NEW-01 d5849c8d, 382 tests OK).
  `candidate/ssm-exit-consolidated` f00e0457 tiene endurecimiento SSM-exit.
- Orden de integración decidido: primero las implementaciones en curso
  (install/dispatch/admisión/E2E), después paquete + HA-NEW-01, después
  Ed25519 tras re-auditoría, y el broker solo con dictamen reanudado.
  Así se evita conflicto con `release.install` en infra/host-agent.

## Frentes

| Frente | Estado | Evidencia | Próxima acción |
|---|---|---|---|
| PROD (latch Gen15/16) | Auditado: NO-GO; camino = sucesión Gen16 | informe subagente + docs main | Autorizaciones delimitadas |
| Host Agent (pull) | Auditoría pendiente; implementación `release.install` en curso | `infra/host-agent/` | Revisión independiente |
| Control Bakatá | Auditado; implementación dispatch host-pull en curso | informe subagente | Revisión independiente |
| Entorno git | Anomalía diagnosticada, sin tocar | `dev_doctor` | Fix coordinado fuera de este bloque |

### Consolidado Control Bakatá (main efe974ef)

- Criterios a (identifica PROD), b (selección de SHA de main) y c (Full CI)
  CUMPLIDOS. d (dispatcher/Host Agent sin SSM), e (recibos), f (rollback) y
  g (E2E) AUSENTES o PARCIALES.
- P0: `release.install` no soportado (`host_agent_catalog.py:21/:39`);
  sin escritor de slot ni aprobación del propietario en Control; despacho
  sigue por SSM (`bakata_ops_dispatch.py:332`); sin admisión de recibo
  autenticado; sin E2E/rollback acreditados.
- P1: deriva activation active/blocked (no tocar sin autoridad), portal
  detrás de main, acreditación viva del Host Agent (signer/PKI/systemd).
- Rama `a5/host-agent-pull-validation`: 6 commits, solo docs + test offline
  de validación (sin implementación). No se duplica.

## Implementaciones en curso (worktrees independientes)

- `feat/host-pull-install` en
  `C:\Users\25fel\.local\share\opencode\worktree\846971\host-pull-install`
  (subagente `ses_d78f11058ffeYiwD5QyXEsCH2f`): operación `release.install`
  del Host Agent, invocación fija, CAS de latch, consumo único de CID,
  cero SSM, tests negativos.
- `feat/control-host-pull-dispatch` COMPLETADA en
  `C:\Users\25fel\.local\share\opencode\worktree\846971\control-host-pull-dispatch`
  (subagente `ses_d78f11056ffeP5ndLkTa0FeMcI`, SHA d6cebf1d): nuevo
  `infra/ops-control/release_host_pull.py` (1071 líneas) + 44 tests.
  SlotProjection con CAS estricto (epoch/secuencia), OwnerApprovalPublisher
  create-only desde worker separado, dispatch con doble opt-in y rechazo
  explícito de SSM, adaptador único de nombres Control↔Host, binding de
  identidad del recibo. Verificación propia del orquestador: 44 tests OK y
  ausencia real de cliente/send_command SSM. Ruta SSM existente intacta y
  `ADAPTERS["production"]["activation"]` sigue `blocked`.
- `feat/host-pull-e2e-contract` COMPLETADA en
  `C:\Users\25fel\.local\share\opencode\worktree\846971\host-pull-e2e`
  (subagente `ses_d78efd98bffefUaOebwTDRmofS`, SHA 2ba9aafe): matriz de 43
  campos + `scripts/test_bci_host_pull_e2e.py` (25 tests OK, 4 skips
  esperados hasta integrar). Divergencias detectadas y enrutadas:
  nombres de pins Control↔Host, digest con/sin prefijo `sha256:`,
  `operation_id`/`host_epoch`/`sequence` ausentes del latch v1, y recibo v1
  de Control que exige campos SSM que Host no produce (se define recibo v2
  host-pull o fuente verificada alternativa; nunca fabricar SSM).
  Correcciones enviadas a los implementadores de install, dispatch y
  admisión de recibos; Ed25519 queda en el frente de Sol.
- `feat/control-receipt-admission` COMPLETADA en
  `C:\Users\25fel\.local\share\opencode\worktree\846971\control-receipt-admission`
  (subagente `ses_d78ee9459ffeBXGA3mqd0XlkIW`, SHA 5f4ef5f7): recibo v2
  host-pull con esquema cerrado, adaptador único Host→Control, evidencia
  independiente, anti-replay/downgrade y reconciliación fail-closed; 43
  tests nuevos. Integrada en `recovery/prod-ssm-exit`; regresiones de las 9
  suites de Control verdes y E2E 25 OK/4 skips.
- `feat/host-pull-e2e-rollback` COMPLETADA en
  `C:\Users\25fel\.local\share\opencode\worktree\846971\host-pull-e2e-rollback`
  (subagente `ses_d78ee9457ffenlO5QhusdcXcFS`, SHA 2a76fece): 50 tests
  (12 skips Windows / 10 WSL), 40 activos hoy, 10 gates que se auto-activan
  al integrar install/dispatch/admisión. `bci fast` verde. Integrada en
  `recovery/prod-ssm-exit` y re-verificada allí (50 tests OK).
- `sol/host-identity-ed25519` COMPLETADA en
  `C:\Users\25fel\.local\share\opencode\worktree\846971\sol-host-identity`
  (subagente `ses_d78e6f22effer7e06zG7CSmyrh`, SHA 22dbe4b6): broker STS con
  allowlist, PKI preparada y firma Ed25519 obligatoria del propietario;
  527 tests (50 skips), 0 fallos; 24 archivos en infra/host-agent. NO-GO
  operativo: requiere ratificación del propietario y AWS/sandbox. Riesgo de
  merge con release.install en host_agent_runtime.py:436-467 y :785.
  Revisión independiente en curso (`ses_d78da344effe4WZSKtrnbskwye`).

## Divergencias de la matriz (estado en recovery/prod-ssm-exit)

| # | Divergencia | Estado |
|---|---|---|
| 1 | Nombres de pins Control↔Host | RESUELTA (adaptador único, rama dispatch) |
| 2 | Digest `sha256:` vs hex | RESUELTA (round-trip en adaptador) |
| 3 | `operation_id` ausente del latch | RESUELTA (delivery_binding CAS) |
| 4 | `host_epoch`/`sequence` ausentes del latch | RESUELTA (slot CAS) |
| 5 | Recibo v1 exige campos SSM | RESUELTA (recibo v2 host-pull sin campos SSM, 5f4ef5f7) |
| 6 | Esquemas/estados de recibo distintos | RESUELTA (esquema cerrado v2 + matcher `verifying`) |
| 7 | `owner_sub` solo se autentica en Control | PARCIAL (Control lado B; Cognito efectivo es gate externo) |
| 8 | Firmas Ed25519 solo documento | CANDIDATA (Sol 22dbe4b6, en revisión independiente) |
| 9 | Pins composite/manifest solo-Host | DOCUMENTADA en matriz; proyección explícita |
- Línea base verificada en efe974ef: Host Agent 381 tests OK (35 skips
  POSIX-only en Windows).
- `sol/host-identity-ed25519` en
  `C:\Users\25fel\.local\share\opencode\worktree\846971\sol-host-identity`
  (subagente `ses_d78e6f22effer7e06zG7CSmyrh`, modelo verificado
  `openai/gpt-6.2-sol#high`): bloqueantes de broker STS,
  identidad viva/PKI y verificación Ed25519 del propietario, reutilizando
  ramas 7b71a1b3 y b3c4a1bc. Sin auditoría general ni rediseño.
  Nota: el intento previo en SubQ fue interrumpido al corregir el modelo.
- `integration/host-prereqs` en
  `C:\Users\25fel\.local\share\opencode\worktree\846971\host-prereqs-integration`:
  merges limpios de 54dab5bd (paquete) y d5849c8d (HA-NEW-01); suite
  Windows 450 tests OK (41 skips POSIX-only).
- Pruebas POSIX: árbol exportado a `/tmp/host-agent-posix` en WSL
  Ubuntu-24.04 (Python 3.12): 450 tests OK, 8 skips ambientales.
  Reintento como root: 450 tests OK, 6 skips (`boto3` ausente ×4,
  árbol sin `.git` ×1, test que se salta al ser root ×1); los tests de
  dos UIDs reales se ejecutaron. Cobertura combinada: los tests que
  dependen de boto3 ya corren en Windows, y los POSIX-only en WSL.
- Integración: se hará en `recovery/prod-ssm-exit` (este worktree) cuando
  las tres ramas devuelvan informes; luego revisión independiente (rol Sol)
  y Full CI del candidato definitivo antes de fusionar.
- Restricción vigente: NO activar el binding de producción ni retirar el
  gate read-only del portal sin requisitos de seguridad cumplidos y
  autorización.

## Subagentes activos

- Host Agent audit: `ses_d78fba236ffevLup5AoiicSBBV`
- Host pull install impl: `ses_d78f11058ffeYiwD5QyXEsCH2f`
- Control dispatch impl: `ses_d78f11056ffeP5ndLkTa0FeMcI`
- Control audit: `ses_d78fba229ffexRxF72O3Dk7MbH` (COMPLETADO)
- PROD latch audit: `ses_d78fba228ffekh7HNpdvQIQOo3` (COMPLETADO)

## Autorizaciones operativas (paquete consolidado)

Solo lectura / entorno (necesarias AHORA para avanzar):
1. **Credencial AWS de lectura** (operador): `aws sso login --profile bakata`.
   Con ella se lee, en solo lectura, el latch
   `s3://bakata-control-storage-packagebucket-e2v3ayi3y7c3/observability/releases/production/dispatch-latch.json`
   (cuenta 765761474007, us-east-1, nodo `mi-00a0a0f9c8820db5c`) para obtener
   CorrelationId/CommandId de L15 y ejecutar `scripts/gen16-owner-evidence.ps1`
   con perfil dedicado (nunca `default`). Sin `SendCommand` ni sesiones nuevas.
2. **Docker Desktop** (operador): arrancarlo para las suites locales. No se
   detienen contenedores de otros agentes ni se reinicia Docker/WSL.

Actos de autoridad (delimitados, requieren aprobación explícita):
3. Custodia de claves Ed25519 de propietario/verificador + contrato de
   rotación/revocación (hoy no aprovisionadas).
4. Firma de la decisión `baseline=irreconstructible` (matriz de fuentes,
   pines L15) y del claim v2 del caso.
5. Cercado IAM: epoch de exclusión y drenaje de emisores/sesiones/host/
   publicador (documento, no ejecutado).
6. Change set IAM de dispatcher/closeout/verificador/host-agent con pruebas
   negativas de permisos efectivos.
7. CAS material de reserva Gen16: un único intento `If-Match` del ETag de L15,
   tras evento de intento que consume la concesión; transporte único = pull
   (alineado con el objetivo de no depender de SSM).
8. Staging separado de Gen16, admisión create-only de CID16 y, tras L16
   confirmada, emisión/dispatch (acto distinto de la reserva).
9. Entorno GitHub `production`: exigir required reviewers y
   prevent self-review (hoy solo tiene branch_policy; verificado con `gh`).
10. STOP condicional: si alguna fuente resulta recuperable o aparece indicio
    positivo de efecto de Gen15, detener Gen16 y volver a la vía PNE ordinaria.

## Escalamientos

- Política vigente: SubQ Savant 1.4 Free Max orquesta y ejecuta. Sol (GPT-6.2
  High) y Claude Sonnet comparten nivel de escalamiento: Sol para
  arquitectura, seguridad, criptografía, contratos, concurrencia e
  integración; Sonnet para implementación compleja, depuración,
  refactorización, regresiones y optimización. Ambos pueden correr en
  paralelo si los problemas son independientes; revisión cruzada en cambios
  críticos. Claude Opus solo para bloqueantes persistentes. No se escalan
  tareas rutinarias.
- En curso: Sol High (`openai/gpt-6.2-sol#high`) en
  `ses_d77142895ffeRGAHKzqfmO6scY` corrigiendo la proyección `install`
  (slot real, binding al candidato sin colisión de operation_id, pines
  install en la aprobación firmada).
- Modelos verificados en esta sesión: proveedor `openai`
  (`gpt-6.2-sol#high`), `amazon-bedrock` (Sol/Sonnet/Opus) y `opencode`
  (modelos gratuitos). No se inventan identificadores.

## Requisitos operativos para la ventana viva (preparados, no ejecutados)

Orden mínimo seguro. Cada fila requiere autorización explícita y evidencia propia.

| # | Requisito | Evidencia que lo cierra | Estado |
|---|---|---|---|
| 1 | Credencial AWS de lectura: `aws sso login --profile bakata` | `aws sts get-caller-identity` OK | BLOQUEADO (SSO expirado) |
| 2 | Lectura del latch L15 y estado del comando | `scripts/gen16-owner-evidence.ps1` con perfil dedicado | PENDIENTE credencial |
| 3 | PKI del Host Agent: CA offline, hoja del broker `CN bakata-host-agent-broker-bakata-prod-4gb`, trust anchor y perfil Roles Anywhere | certificados y ARNs efectivos, sin claves privadas en Git | PENDIENTE autorización |
| 4 | IAM: crear `BakataHostAgentBroker` desde `bakata-host-agent-broker.proposed.json`, reemplazar trusts destino de forma atómica, re-verificar Deny del bucket | readback IAM + pruebas negativas de permisos efectivos | PENDIENTE autorización |
| 5 | Gen16: pines reales L15/C15, decisión `baseline=irreconstructible` firmada, claves Ed25519 de propietario/verificador | expediente firmado + versiones/digests | PENDIENTE autorización/datos |
| 6 | Cercado IAM y drenaje del epoch (emisores, sesiones, host, publicador) | evidencia de exclusión efectiva y `t_corte` | PENDIENTE autorización |
| 7 | Unidades del Host Agent instaladas (broker socket/service, poller, stage/install executor) | unidades activas + A-2 | PENDIENTE autorización |
| 8 | Ventana A-12: SSM enmascarado >900 s, cero eventos SSM en CloudTrail, rollback/rescate ensayados | evidencia JSON de la ventana | PENDIENTE ventana |
| 9 | Reserva Gen16 por CAS único `If-Match` (transporte pull) y, después, admisión CID16 y emisión L16 | `VersionId`/ETag nuevos verificados | PENDIENTE autorización |
| 10 | Entorno GitHub `production`: required reviewers y prevent self-review | `gh api .../environments/production` | HOY AUSENTE (solo branch_policy) |

## Cierre del bloque host-pull (en curso)

- Consolidación `recovery/prod-ssm-exit` = a5b3e050 (WIP): allowlist
  explícita stage/install, `install_binding` (stage exacto, mismo host y
  mismo `parameters_sha256`), admisión de recibos v2 y E2E Ed25519 de Sol
  75c46e20 integrados. Línea base: Host 634 OK, E2E contrato 25 OK,
  rollback 47 OK, dispatch 47 OK, admisión 43 OK.
- Pendiente de admisión: acreditación de INSTALACIÓN
  (`bakata-host-agent-installation-accreditation-v1`, espejo cerrado del
  validador del Host) sin mezclarla con staging ni desbloquear el latch.
  Subagente `ses_d773837a3ffeJJYn3sWBc27M2I` (worktree
  `control-install-accreditation`, solo release_receipt_admission.py + su test).
  COMPLETADO e5e5fbcf: 56 tests de admisión OK (13 nuevos), integrado por
  fast-forward en `recovery/prod-ssm-exit`; proyección `verifying`,
  `deployment_verified=false`, latch nunca escrito.
- Pendiente de E2E: flujo integral Control → dispatcher → Host →
  release.install → recibo autenticado → Control, con rollback y negativos.
  Subagente `ses_d773837a1ffezvD7K5VaQEbQNh` (worktree `host-pull-e2e-integral`,
  solo test_bci_host_pull_e2e_integral.py nuevo + corrección del rollback).
- Después: integrar ambas entregas, revisión independiente de Sol High del
  candidato consolidado, corregir hallazgos y Full CI único del SHA final.

## Próximas acciones

- Recibir el fix de Sol High, re-ejecutar suites Host + E2E + regresiones Control.
- Revisión independiente del candidato consolidado.
- Full CI único sobre el SHA definitivo antes de fusionar.
- Solicitar al operador SSO y las autorizaciones de la tabla anterior.

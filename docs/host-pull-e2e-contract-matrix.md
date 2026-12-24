# Matriz de contrato compartido — canal host-pull

Base: `efe974ef45acd0c8ab30bf7bdf20f7728a157f4c` (`origin/main`). Cada nombre de
esta matriz está citado desde `main`; no se inventa ninguno. La columna
**Canónico** fija el nombre que la proyección host-pull debe preservar entre
Control y Host Agent. Cuando `main` todavía tiene dos nombres para el mismo
concepto se listan ambos y la fila se marca **DIVERGENCIA**: la integración
(`feat/host-pull-install`, `feat/control-host-pull-dispatch`) debe mapearlos de
forma explícita, nunca renombrar en silencio.

Leyenda: **C** = Control (`infra/ops-control`), **H** = Host Agent
(`infra/host-agent`), **D** = documento congelado (`docs`).

## 1. Matriz de campos

| # | Concepto | Canónico | Control (`main`) | Host (`main`) | Semántica / proyección |
|---|---|---|---|---|---|
| 1 | SHA del candidato | `sha` | `release_receipt.py:30` (`build(*, sha)`), `:40`; `release_ledger.py:244` (`PROD_BINDING`); `release_dispatch_latch.py:95` (`RELEASE_SHA`); `release_request_api.py:29` (`PINS`) | `host_agent_catalog.py:27`; `host_agent_envelope.py:158` (`SHA40`); `host_agent_receipt.py:121,135` | 40 hex minúsculas. Es el mismo commit candidato en ambos lados; Control lo pide a GitHub y Host lo recibe como pin del slot. |
| 2 | Pin CI run | `ci_run_id` | `release_request_api.py:29` como `ci_run`; `release_receipt.py:30,73` como `ci_run`; `release_ledger.py:244` | `host_agent_catalog.py:28`; `host_agent_envelope.py:160-161`; `host_agent_receipt.py:141-142` | **DIVERGENCIA** de nombre: `ci_run` (C) ↔ `ci_run_id` (H). Entero positivo. |
| 3 | Pin CI attempt | `ci_run_attempt` | `release_request_api.py:30` como `ci_attempt`; `release_receipt.py:31,73` | `host_agent_catalog.py:28`; `host_agent_envelope.py:160-161`; `host_agent_receipt.py:141-142` | **DIVERGENCIA**: `ci_attempt` (C) ↔ `ci_run_attempt` (H). Entero positivo. |
| 4 | Pin BPR run | `bpr_run_id` | `release_request_api.py:29` como `publisher_run`; `release_center.py:490` | `host_agent_catalog.py:29`; `host_agent_envelope.py:160-161`; `host_agent_receipt.py:143` (`bpr.run_id`) | **DIVERGENCIA**: `publisher_run` (C) ↔ `bpr_run_id` (H). Entero positivo. |
| 5 | Pin BPR attempt | `bpr_run_attempt` | `release_request_api.py:30` como `publisher_attempt`; `release_center.py:490` | `host_agent_catalog.py:29`; `host_agent_envelope.py:160-161`; `host_agent_receipt.py:144` | **DIVERGENCIA**: `publisher_attempt` (C) ↔ `bpr_run_attempt` (H). Entero positivo. |
| 6 | Pin artefacto BPR | `bpr_artifact_id` | `release_request_api.py:29` como `artifact_id`; `release_center.py:490` | `host_agent_catalog.py:29`; `host_agent_envelope.py:160-161`; `host_agent_receipt.py:145` | **DIVERGENCIA**: `artifact_id` (C) ↔ `bpr_artifact_id` (H). Entero positivo. |
| 7 | Digest del artefacto BPR | `bpr_artifact_digest` | `release_request_api.py:30` como `github_digest` (`sha256:<64hex>`, `release_center.py:19`); `release_ledger.py:245` | `host_agent_catalog.py:29`; `host_agent_envelope.py:163`; `host_agent_receipt.py:146` | **DIVERGENCIA de forma**: C lleva prefijo `sha256:`, H digest desnudo de 64 hex (D `bakata-prod-dispatch-latch.md:9` ya anota esa diferencia). La proyección debe quitar/añadir el prefijo en un solo adaptador. |
| 8 | Digest compuesto | `composite_digest` | Sin campo en el recibo v1 (`release_ledger.py:244-250`) | `host_agent_catalog.py:30`; `host_agent_envelope.py:162`; `host_agent_receipt.py:138` | **DIVERGENCIA**: pin solo-Host. Control no transporta el digest del composite; o se añade al recibo/expediente o se documenta que no condiciona la admisión de Control. |
| 9 | Versión del composite | `composite_version` | Sin campo | `host_agent_catalog.py:30`; `host_agent_envelope.py:168` (`opaque_version`); `host_agent_receipt.py:139` | **DIVERGENCIA**: VersionId S3 opaco, solo-Host. |
| 10 | Bytes del composite | `composite_bytes` | Sin campo | `host_agent_catalog.py:30`; `host_agent_envelope.py:162`; `host_agent_receipt.py:140` | **DIVERGENCIA**: entero positivo, solo-Host. |
| 11 | Digest del manifiesto runtime | `manifest_digest` | `release_receipt.py:30` como `runtime_digest`; `release_ledger.py:246` | `host_agent_catalog.py:31`; `host_agent_envelope.py:164`; `host_agent_receipt.py:136-137` | **DIVERGENCIA**: `runtime_digest` (C) ↔ `manifest_digest` (H). Es el digest del `runtime-manifest.json`; `release_name = sha + "-" + manifest_digest` en H (`host_agent_receipt.py:137`, `host_agent_stage.py:355-357`). |
| 12 | Digest de la política de migración | `migration_policy_digest` | Sin campo en el recibo v1 | `host_agent_catalog.py:31`; `host_agent_envelope.py:164`; `host_agent_receipt.py:147` (`migration_policy.sha256`) | **DIVERGENCIA**: solo-Host. La política textual (`no-data-change`/`backward-compatible`) no es pin de operación; solo su digest. |
| 13 | Digest del paquete del ejecutor | `executor_package_digest` | Sin campo en el recibo v1 | `host_agent_catalog.py:31`; `host_agent_envelope.py:164`; `host_agent_receipt.py:148-149` | **DIVERGENCIA**: solo-Host. |
| 14 | Correlation id | `correlation_id` | `release_request_api.py:18` (prefijo de intake), `:241`; `release_ledger.py:244`; `release_dispatch_latch.py:54`; `release_recovery.py:1213` (`predecessor_correlation_id`), `:1220` (`successor_correlation_id`); derivación `release_center.py:456-462` y verificación `release_ledger.py:294-299` | `host_agent_catalog.py:32`; `host_agent_envelope.py:165`; `host_agent_receipt.py:134` | 64 hex. Control lo deriva de `{sha,target,ci_run,ci_attempt,artifact_id}`; Host lo recibe como pin y lo coteja contra la observación. Mismo valor, no se recalcula en el Host. |
| 15 | Operation id | `operation_id` | Sin campo en el latch v1 (`release_dispatch_latch.py:54-56`); Control usa `correlation_id` + `command_id` | `host_agent_envelope.py:35` (`FIELDS`), `:40` (`APPROVAL_FIELDS`), `:177-189`; `host_agent_catalog.py:32` (repetido en parámetros); `host_agent_claim.py:20`; `host_agent_receipt.py:31` | **DIVERGENCIA**: el id de operación nace en el slot. La aprobación del propietario lo repite dos veces (`host_agent_envelope.py:188-189`) y claim/recibo lo arrastran. Control debe persistirlo en el slot/latch para poder proyectar el recibo. |
| 16 | Identidad del host | `host_id` | `release_recovery.py:1213-1214` (`host_name`,`host_node`), `:1225` (`PROD_HOST_NAME="bakata-prod-4gb"`); `release_ledger.py:239` (`PROD_NODE="mi-00a0a0f9c8820db5c"`) | `host_agent_envelope.py:30` (`HOST_ID`), `:35`, `:44`, `:244-247`; `host_agent_slot.py:135-138` (clave del slot); `host_agent_claim.py:20`; `host_agent_receipt.py:32` | `host_id` es el nombre lógico (`bakata-prod-4gb`); `managed_node` es el id de instancia SSM. En host-pull no hay SSM: el recibo de Host solo lleva `host_id`. Control debe casar `host_name` con `host_id`. |
| 17 | Epoch del host | `host_epoch` | Sin campo en el latch v1; Control usa `generation` (`release_dispatch_latch.py:54-56`, `:147`) | `host_agent_envelope.py:35`, `:44`, `:248-249`, `:252-254`; `host_agent_claim.py:21`; `host_agent_receipt.py:32`; `host_agent_state.py:386-409` (`high-water`) | Entero positivo. Junto con `sequence` forma el high-water local monótono; un epoch menor nunca se acepta. |
| 18 | Secuencia | `sequence` | Sin campo en el latch v1; Control usa `run_attempt`/`generation` | `host_agent_envelope.py:35`, `:44`, `:252-254`; `host_agent_claim.py:21`; `host_agent_receipt.py:32`; `host_agent_state.py:386-409` | Entero positivo. Repetir `(host_epoch, sequence)` es regresión. |
| 19 | Estado del slot | `slot.state` | `host-agent/README.md:232-233`: la proyección `ready`/`idle`/`suspended` con CAS queda fuera de este MVP | `host_agent_envelope.py:43-45` (`SLOT_FIELDS`, `SLOT_STATES`), `:208-223`; `host_agent_slot.py:119-124`, `:293-308` | Un slot `ready` **es** un operation envelope completo; `idle`/`suspended` son el documento `bakata-host-agent-slot-v1`. Fases del latch (`reserved`→`send-intent`→`command-recorded`→`reconciliation-required`, `release_dispatch_latch.py:57-60`) son el estado interno de Control, no el estado del slot. |
| 20 | ETag del slot | `slot_etag` | No aplica al latch: su ETag es de otro objeto (fila 27) | `host_agent_slot.py:31` (`ETAG`), `:279-292`; `host_agent_claim.py:21`; `host_agent_state.py:53` (`_ETAG`), `:1196-1197`, `:1218` | `"<32 hex>"` entre comillas. Es el ETag del objeto slot que el Host verifica y custodia en claim/entry. No confundir con el ETag del latch. |
| 21 | Payload firmado | `bakata-ed25519-v1\|<purpose>\|<sha256hex(payload-canónico)>` | D `host-agent-ed25519-contract.md:32-45`; propósitos de recuperación `release_recovery.py:730`, `:1210` | D `host-agent-ed25519-contract.md:32-45`; JSON canónico `host_agent_envelope.py:116-120` | Se firma el SHA-256 del JSON canónico sin `signature_ed25519`/`key_id`/`alg`, con prefijo de dominio fijo por propósito. En `main` no hay verificación de firmas: es contrato declarado (D `:126-128`). |
| 22 | Propósito de firma: propietario | `owner-authorization` | D `host-agent-ed25519-contract.md:21-25`, `:47-51`; aprobación tipada `release_recovery.py:1210` | D `host-agent-ed25519-contract.md:21-25`, `:47-51`; `owner_sub` en `host_agent_envelope.py:40` | Autoriza la operación exacta; no autoriza ejecución por sí sola. Una clave por propósito, nunca reutilizada (D `:27-30`). |
| 23 | Propósito de firma: verificador | `verifier-attestation` | D `host-agent-ed25519-contract.md:21-25`, `:52-55`; `release_recovery.py:730` (`extraordinary-gen15-baseline-verifier`) | D `host-agent-ed25519-contract.md:21-25`, `:52-55` | Atestigua evidencia; `execution_authorized=false` se mantiene. |
| 24 | Propósito de firma: host | `host-identity` | D `host-agent-ed25519-contract.md:21-25`, `:56-60` | D `host-agent-ed25519-contract.md:21-25`, `:56-60`; pins de slot/claim/aprobación en `host_agent_receipt.py:218-223` | Liga el recibo a host/epoch/claim. No es verificación de despliegue (`deployment_verified=false`). |
| 25 | Transporte | `transport=host-pull` | `release_recovery.py:1211-1224` (`RESERVATION_TRANSPORTS`), D `bakata-prod-dispatch-latch.md:3` y `host-agent/README.md:179` | `host_agent_slot.py:24-25` (prefijo propio), `host_agent_receipt.py:1-13` (recibo no-SSM) | El valor literal `"host-pull"` ya está declarado en Control. En la rama host-pull no hay `send_command`: el payload del slot y el recibo no admiten campos SSM. |
| 26 | Generación del latch | `generation` | `release_dispatch_latch.py:54-56`, `:147`; sucesión `generation+1` D `bakata-prod-dispatch-latch.md:53-57` | No aplica (estado de Control) | Entero positivo. Es la versión lógica del latch, distinta de `host_epoch`. |
| 27 | ETag esperado del latch | `latch_etag` | `release_dispatch_latch.py:53` (`ETAG = "[0-9a-f]{32}"`), `:469-474`, `:519-540` (`IfMatch: previous["etag"]` o `IfNoneMatch: "*"`), D `bakata-prod-dispatch-latch.md:3` | No aplica | `"<32 hex>"`. Un CAS perdido es `Blocked`, nunca propiedad inferida. |
| 28 | Nonce del latch | `nonce` | `release_dispatch_latch.py:54-56`, `:146`; generador `:107-121` | `host_agent_envelope.py:35` (`nonce`), `host_agent_claim.py:20` | 64 hex. Hay dos nonces distintos: el del latch (Control) y el de la operación (Host/claim). La matriz exige no confundirlos. |
| 29 | Fase del latch | `phase` | `release_dispatch_latch.py:57-60`, `:148-155` | No aplica | `reserved`, `send-intent`, `command-recorded`, `reconciliation-required`, `cancelled-before-send`. |
| 30 | Pin de la aprobación (versión/digest) | `approval_version_id` / `approval_sha256` | No hay aprobación host-pull en `main` | `host_agent_envelope.py:38` (`APPROVAL_REF_FIELDS`), `:197-202`; `host_agent_claim.py:22-23`; `host_agent_receipt.py:33-34` | VersionId opaco + 64 hex. El slot fija ambos; el Host lee exactamente esa versión (`host_agent_slot.py:320-337`). |
| 31 | Pin del claim (versión/digest) | `claim_version_id` / `claim_sha256` | No aplica (el claim es del Host) | `host_agent_claim.py:127-128`; `host_agent_receipt.py:33-34`; `host_agent_state.py:1222-1227` | El claim es create-only: solo el ACK de su propio PUT condicional acredita propiedad (`host_agent_claim.py:1-9`, `:106-128`). |
| 32 | Esquema del recibo (Host) | `bakata-host-agent-receipt-v1` | — | `host_agent_receipt.py:21` | Esquema cerrado; `FIELDS` en `:30-36`. |
| 33 | Esquema del recibo (Control) | `bakata-control-prod-receipt-v1` | `release_ledger.py:237`; consumidor `release_receipt_transport.py:54-120` | — | **DIVERGENCIA de esquema**: el recibo de Host no es el recibo v1 de Control. La proyección es responsabilidad de la rama dispatch. |
| 34 | Estado del recibo (Host) | `succeeded` \| `blocked` \| `failed` | — | `host_agent_receipt.py:24`; razones `:25-29` | Estado terminal del ejecutor de Host. |
| 35 | Estado del recibo (Control) | `verifying` (nunca `succeeded` por coincidencia) | `release_ledger.py:317-320`; `release_receipt_transport.py:77-79` | `host_agent_receipt.py:230-231` (`execution_authorized=false`) | El matcher de Control devuelve `state="verifying"` y `deployment_verified=false` incluso con contrato perfecto (D `bakata-prod-receipt-contract.md:12`). |
| 36 | Campo de cierre: despliegue verificado | `deployment_verified` | `release_ledger.py:317-320`; `release_dispatch.py:16` | `host_agent_receipt.py:36`, `:230`, `:244` (`is not False` ⇒ inválido) | Siempre `false` en ambos lados; una coincidencia de contrato no lo cambia. |
| 37 | Campo de cierre: ejecución autorizada | `execution_authorized` | `release_dispatch_latch.py:56`, `:145` (`is not False` ⇒ inválido); `release_recovery.py:1239`; `release_dispatch_latch.py:169` | `host_agent_receipt.py:36`, `:231`, `:245`; `host_agent_stage.py:426-428` | Siempre `false`. |
| 38 | Campo de cierre: recuperación comercial | `commercial_recovery_verified` | `release_receipt.py:83`; `release_ledger.py:250`, `:307` | No existe (fuera del alcance del Host) | Siempre `false` en Control. |
| 39 | Resultado de cierre (latch) | `outcome` | `release_dispatch_latch.py:61-63` (`succeeded-verified`), `:37-50` (`failed-verified-no-effect`, `failed-insufficient-evidence`) | No aplica | Un solo slot create-only por generación; éxito y fallo compiten en la misma clave. |
| 40 | Campos del cierre | `CLOSEOUT_FIELDS` / `FAILURE_CLOSEOUT_FIELDS` / `EXTRA_CLOSEOUT_FIELDS` | `release_dispatch_latch.py:61-63`, `:68-75`, `:76-88` | No aplica | Incluyen pins de latch (`latch_version_id`, `latch_etag`, `latch_sha256`), recibo (`receipt_version`, `receipt_sha256`), admisión y `execution_authorized`. |
| 41 | Resultado del dispatch | `bakata-control-dispatch-outcome-v1` | `release_dispatch.py:11`, `:14-29`, `:39-68` | No aplica | Estados `dispatched`/`reconciliation-required`; `deployment_verified=false` siempre. |
| 42 | Hash de parámetros | `parameters_sha256` | No hay bolsa de parámetros del slot en `main` | `host_agent_envelope.py:37`, `:190-192`; `host_agent_claim.py:20`; `host_agent_receipt.py` (vía claim) | SHA-256 del JSON canónico de `parameters`. Liga el payload firmado a la operación. |
| 43 | Owner de la aprobación | `owner_sub` | `release_request_api.py:28` (`SUB`), `:136-154` (el token debe traer `sub == owner_sub`), `:242`, `:249-258` | `host_agent_envelope.py:32`, `:40`, `:232-233` (solo forma; la autenticación Cognito es contrato de Control, `host-agent/README.md:234-236`) | UUID en minúsculas. El Host no conoce al propietario esperado: solo valida forma y consistencia con la operación. La igualdad con el owner autenticado es de Control. |

## 2. Reglas de identidad y CAS

1. **Una entrega = un binding completo.** El recibo de Host liga
   `operation_id`, `nonce`, `host_id`, `host_epoch`, `sequence`,
   `slot_version_id`, `slot_sha256`, `claim_version_id`, `claim_sha256`,
   `approval_version_id`, `approval_sha256`
   (`host_agent_receipt.py:30-36`, `:298-360`). Un recibo bien formado de otro
   slot/nonce/epoch/secuencia **no** cierra esta entrega.
2. **Create-only.** Claim (`host_agent_claim.py:106-128`) y recibo
   (`host_agent_receipt.py:392-423`) son un único PUT condicional
   `IfNoneMatch: "*"`, con checksum SHA-256, SSE AES256 y VersionId verificado.
   Un 409/412/timeout es `ClaimNotOwned`/`ReceiptReconciliationRequired`, nunca
   autoridad ni replay automático.
3. **CAS del latch.** `DispatchLatch._write` usa `IfNoneMatch: "*"` en la
   primera creación y `IfMatch: previous["etag"]` en las transiciones
   (`release_dispatch_latch.py:519-540`); una respuesta perdida bloquea
   (`:536-539`).
4. **High-water local.** `(host_epoch, sequence)` estrictamente mayor
   (`host_agent_envelope.py:252-254`); el estado local rechaza retrocesos
   (`host_agent_state.py:398-409`).

## 3. Divergencias que la integración debe cerrar (no resueltas en `main`)

| Divergencia | Evidencia en `main` | Efecto |
|---|---|---|
| Nombres de pins CI/BPR distintos entre Control y Host | filas 2-7 | La proyección necesita un adaptador nombre-a-nombre; un rename silencioso rompe el binding. |
| `github_digest` con prefijo `sha256:` vs digest desnudo | filas 7, `release_center.py:19`, `host_agent_envelope.py:163` | Normalizar en un solo punto. |
| `operation_id` no existe en el latch | fila 15, `release_dispatch_latch.py:54-56` | Control no puede citar la operación del slot sin persistirla. |
| `host_epoch`/`sequence` no existen en el latch | filas 17-18 | La proyección debe escribir el slot con esos valores y su CAS propio. |
| El recibo v1 de Control exige `command_id`, `managed_node`, `document` (SSM) | `release_ledger.py:244-247`, `release_receipt.py:30-33`, `:56-59` | El recibo de Host **no fabrica ningún campo SSM** (`host_agent_receipt.py:1-9`). O se define un recibo v2 host-pull o el dispatcher aporta esos campos desde otra fuente verificada; no pueden salir del recibo de Host. |
| Esquemas y estados de recibo distintos | filas 32-35 | La proyección Host→Control es obligatoria y debe ser explícita. |
| `owner_sub` solo se autentica en Control | fila 43 | El Host solo comprueba forma; la separación de personas/roles es de Control. |
| Firmas Ed25519 son contrato declarado, no código | fila 21, D `host-agent-ed25519-contract.md:126-128` | Hasta que A1/propietario decida (D `:109-119`), el canal confía en IAM/TLS + Deny de bucket. |

## 4. Casos negativos cubiertos por `scripts/test_bci_host_pull_e2e.py`

| Caso | Aserción |
|---|---|
| Replay | Segundo claim create-only falla; un recibo de otra entrega no cierra el slot; re-publicar no re-ejecuta. |
| Epoch viejo | `envelope.newer` falso; `check_identity` rechaza; `advance_high_water` regresa en error. |
| Secuencia repetida | Igual que epoch, con el mismo epoch y secuencia igual. |
| Owner distinto | `release_request_api.operator` devuelve `None` si el `sub` del token no es el owner esperado; aprobación con owner mal formado o pins distintos se rechaza. |
| SHA no fijado | Falta `sha`, `sha` no es 40 hex, o el hash de parámetros no cubre el sha ⇒ rechazo. |
| Intento de SSM en la rama host-pull | El envelope y el recibo de Host son cerrados y no admiten `command_id`/`managed_node`/`document`; la reserva declara `transport=host-pull`. |
| Recibo ambiguo | ACK perdido ⇒ `ReceiptReconciliationRequired`; nunca `published`/`done` automático. |

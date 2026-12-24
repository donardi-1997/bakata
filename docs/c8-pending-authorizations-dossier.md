# Expediente único de autorizaciones pendientes — sandbox `bakata-sbx-c8-sandbox`

Estado: **expediente para decisión del propietario. No autoriza ni ejecuta
nada; ninguna casilla está marcada.** No declara C8 acreditado ni ratifica
`C8-AMD-1`, DS u OD.
Fecha: 2026-12-18. Cuenta `765761474007`, región `us-east-1`.
Sandbox: `bakata-sbx-c8-sandbox`, Lightsail nano, `3.89.147.155`, sin rol SSM,
**caduca 2026-12-19T19:41Z**.

Un solo documento, **seis límites independientes**. Cada acto tiene alcance
cerrado, evidencia y reversión propios. El PASS de un acto es precondición del
siguiente, nunca sustituto de su autorización. Una autorización general
(«hacer todo») no es válida y ningún GO de sandbox se traslada a PROD.
Los IDs `ACT-…` son nombres de trabajo que fija el propietario.

## 0. Resumen y ruta crítica

| Límite | Actos | ¿Factible antes de la caducidad? | Condición |
|---|---|---|---|
| L1 Sandbox (host) | `ACT-SBX-UNITS` (AE-1) | Sí, si se autoriza ya | Requiere L2-a con readback |
| L2 IAM de pruebas | `ACT-IAM-PROV` (AE-P), `ACT-IDENTITY-SMOKE` (AE-S) | Sí | Ceremonia offline de la CA/hoja sandbox |
| L3 SSM de pruebas | `ACT-SSM-TEST` | Sí | Solo si L4 se va a ejecutar |
| L4 Ventana A-12 | `ACT-C8`, `ACT-A12-MASK-SBX`, `-OBSERVE`, `-DEPLOY`, `-ROLLBACK`, `-CLOSEOUT` | **No** con los gates actuales | Suplente no designado, C8 sin acreditar, BC-1…BC-3 abiertos |
| L5 Extensión de caducidad | `ACT-SBX-EXTEND` | n/a | Necesaria si L4 va a ocurrir |
| L6 PROD | `ACT-PROD-*` | **No se solicita** | Fuera de este expediente |

Resultado operativo: con los gates documentados (`docs/broker-unit-and-a12-window.md`
§2.2, §4.2: «si el suplente está pendiente, AE-6a y AE-2…AE-5 no se pueden
iniciar») la ventana A-12 **no puede abrirse antes de 2026-12-19T19:41Z**. Antes de
esa hora solo caben L1 y L2. Si se quiere L4, L5 es precondición, y L4 sigue
bloqueada por C8/suplente y por el código abierto (ver
`docs/c8-installed-evidence-and-bc-status.md`).

## 1. Hallazgo previo que condiciona L1/L2 (decisión Q-1)

Los roles `BakataHostAgentBroker`, `BakataHostAgentPoller` y
`BakataHostAgentExecutor` ya instalados llevan los **nombres de PROD** y, según
los contratos del repositorio, confían en una hoja con
CN `bakata-host-agent-*-bakata-prod-4gb`. La hoja instalada
(`FC1C842F…E827E`) es la que el procedimiento 3i fija para
`bakata-host-agent-broker-bakata-prod-4gb`.
Con el objetivo parametrizable (`f28c3ca8`), un sandbox usa
`bakata-sbx-c8-sandbox`, CN `bakata-host-agent-*-bakata-sbx-c8-sandbox` y roles
con sufijo `SbxC8`. Por tanto el conjunto ya instalado **no sirve** a la identidad
del sandbox sin que el sandbox actúe con identidad PROD, lo que este expediente
no propone.

- **Q-1a** (a confirmar por el operador): ¿en qué host está la PKI instalada,
  en el sandbox `3.89.147.155` o en el host cuyo nombre fija el 3i
  (`ip-172-26-7-217`, nodo histórico `mi-00a0a0f9c8820db5c`)? El 3i pinnea ese
  host; si la PKI está en el sandbox, su CN seguiría siendo la de PROD.
- **Q-1b**: se propone emitir un conjunto sandbox (L2-a) y dejar el conjunto
  PROD instalado **sin tocar y deshabilitado**.

## 2. L1 — Sandbox (host)

**`ACT-SBX-UNITS`** (AE-1)

| Campo | Contenido |
|---|---|
| Alcance | En `bakata-sbx-c8-sandbox`: selección del objetivo (`sandbox-target.json` exacto + variable `BAKATA_HOST_AGENT_SANDBOX_TARGET` solo en un drop-in sandbox), directorios, `broker.json`, `base-signer.json`, PKI sandbox, marcador `provisioned`, 7 units, `daemon-reload`, `verify` |
| Excluye | Habilitar anchor/perfil, arrancar nada, AWS, SSM, PROD, regla de firewall |
| Prerrequisitos | L2-a con readback; P-1…P-10 del runbook; hoja y CA sandbox por ceremonia offline; el sandbox no debe ser el host PROD |
| Evidencia | Tabla I-0…I-10 (`broker-unit-and-a12-window.md` §1.10), hashes, `verify`, permisos |
| Reversión | §1.9: parar y retirar units con copia hash; el estado local no se borra; reinstalación reproducible |
| Riesgo | Nano (0,5 GB): suficiente para un ensayo inerte; no para cargas A-12 reales |
| Seguridad PROD | La prueba `test_bci_host_agent_target` falla si cualquier fichero de `infra/` fija la variable: ninguna unidad PROD la lleva |

## 3. L2 — IAM de pruebas

**`ACT-IAM-PROV`** (AE-P; todo **deshabilitado**)

| Campo | Contenido |
|---|---|
| Alcance | Bucket `bakata-sbx-c8-sandbox` (versionado, AES256, bloqueo de acceso público, guards derivados); roles `BakataHostAgentBrokerSbxC8`, `…PollerSbxC8`, `…ExecutorSbxC8` (trust solo broker, 3600 s); trust anchor y perfil sandbox **deshabilitados** (900 s); addendum `HostAgentInstallLatch` en el ejecutor sandbox. Propuestas derivadas con `host_agent_target.render_text` desde las revisadas, con su digest |
| Excluye | Habilitar anchor/perfil; tocar roles, anchor, perfil, bucket o guards de PROD; Control; SSM |
| Prerrequisitos | Q-1 resuelta; digest de las propuestas renderizadas; CA sandbox |
| Evidencia | Readback IAM/ARN/huella; `get-bucket-versioning/encryption/policy`; diff revisado frente al render |
| Reversión | Borrar roles y políticas inline sandbox, anchor y perfil sandbox, y vaciar y borrar el bucket sandbox. No se toca ningún recurso PROD |
| Riesgo | Misma cuenta que PROD: aislamiento compensatorio (RT-1/RT-5). Las políticas sandbox solo nombran el bucket sandbox |

**`ACT-IDENTITY-SMOKE`** (AE-S)

| Campo | Contenido |
|---|---|
| Alcance | Habilitar anchor y perfil **sandbox**, arrancar socket y broker, emitir sesiones de prueba con peer-negativos |
| Excluye | `.path`, poller, ejecutor, SSM, cualquier operación, PROD |
| Evidencia | TTL ≤ 900 s; negativos del broker con arnés revisado |
| Reversión | `disable-profile`, `disable-trust-anchor`, parar socket y broker |

## 4. L3 — SSM de pruebas

**`ACT-SSM-TEST`**

| Campo | Contenido |
|---|---|
| Alcance | Activación híbrida y rol de servicio **solo para el sandbox** (nombres a fijar por el propietario), registro del agente SSM en `3.89.147.155`, para ensayar enmascarar y reponer. Sin autoridad `SendCommand` desde Control |
| Excluye | PROD, el nodo `mi-00a0a0f9c8820db5c`, roles de Control, cualquier comando remoto |
| Evidencia | Id del nodo gestionado, activación y rol; estado del agente |
| Reversión | Desregistrar el nodo, borrar activación y rol |
| Coste | Cuota de instancia gestionada de SSM: **no verificada**; el propietario debe confirmarla antes de decidir |
| Dependencia | Solo tiene sentido si se ejecuta `ACT-A12-MASK-SBX` |

## 5. L4 — Ventana A-12 (sandbox)

Cada acto se evalúa y revoca por separado (`broker-unit-and-a12-window.md` §4.1).

| Acto | Alcance | Excluye | Evidencia | Reversión |
|---|---|---|---|---|
| `ACT-C8` (AE-C8) | Designar titular y suplente o excepción **ratificada**, ratificar RTO, custodia del canal, ensayo sandbox y lectura PROD, acta | Declarar C8 acreditado sin acta | Acta firmada, tiempos, revocación de la credencial de ensayo | Revocar o rotar la credencial; retirar la regla de firewall |
| `ACT-A12-MASK-SBX` (AE-6a) | Parar y enmascarar el agente SSM **solo en el sandbox** entre `T_MASK` y `T_CLOSE` | PROD | `inactive` + `masked` | `unmask` + `start`, reponer credenciales |
| `ACT-A12-OBSERVE` (AE-2) | Una `observe/host-health` aprobada | Install, rollback, closeout | Marcas, claim, recibo con VersionId, CloudTrail | Parar `.path`, poller y ejecutor |
| `ACT-A12-DEPLOY` (AE-3) | Un `release.install` exacto | PROD, restauración de datos | Recibo `succeeded`, journal, `current` | No hay deshacer: rollback (AE-4) |
| `ACT-A12-ROLLBACK` (AE-4) | `rollback-release-v1` con dos firmas | Reset del latch | Evidencia de recuperación, terminal `rolled-back` | Si falla: STOP, canal independiente |
| `ACT-A12-CLOSEOUT` (AE-5) | Un `dispatch-closeout/<CID>.json` y fila de ledger | Reescribir cierres | Objeto de cierre y ledger | Terminal; un conflicto se registra |

**Bloqueos reales (no resolubles con esta autorización):** el suplente no está
designado, `C8-AMD-1` no está ratificada y C8 no está acreditado (AE-6a:
«STOP si el suplente está pendiente»). Además AE-5 necesita el delta IAM de
closeout y BC-1…BC-3 siguen abiertos (ver el documento de estado).

## 6. L5 — Extensión de caducidad

**`ACT-SBX-EXTEND`**

| Campo | Contenido |
|---|---|
| Alcance | Mover la caducidad de `2026-12-19T19:41Z` a un instante UTC que fija el propietario. Nada más |
| Mecanismo | **No está en el repositorio**; lo indica el operador (etiqueta, automatización o recordatorio) |
| Coste (estimación, **no verificada**) | Plan nano: la página pública de Lightsail lista USD 5/mes, ≈ USD 0,007/h → ≈ USD 0,17 por 24 h de prórroga; snapshot a USD 0,05 (unidad a confirmar) |
| Evidencia | Readback del nuevo vencimiento |
| Reversión | Restaurar el vencimiento original o destruir el sandbox |
| Condición previa a cualquier vencimiento | Exportar la evidencia a un destino durable (el estado local se pierde con la instancia) |

## 7. L6 — PROD (no se solicita)

Quedan fuera y exigen actos propios, posteriores, con su Full CI de SHA exacto:

| Acto | Qué es |
|---|---|
| `ACT-PROD-IDENTITY` | Habilitar anchor y perfil con nombres PROD (hoy `enabled=false`) |
| `ACT-PROD-IAM-DELTA` | Delta IAM, guards y plantilla de storage de closeout |
| `ACT-PROD-UNITS` | Unidades y servicio del broker en el host PROD |
| `ACT-A12-MASK-PROD` (AE-6b) | Enmascarar SSM en PROD (RS-1; no recomendado) |
| `ACT-PROD-RS0` | Retirada funcional: cerrar y medir `SendCommand` (RS-0) |
| `ACT-GH-PRODUCTION` | Entorno GitHub `production` con reviewers |
| Piloto 7 días, A-0…A-12, revisión independiente | Requisitos de C8 |

## 8. Registro de decisión (en blanco)

Un registro por acto. Un silencio no aprueba.

| Campo | Valor |
|---|---|
| ID de acto | |
| Autoriza / ejecuta / verifica | |
| Cuenta, región, host, entorno | |
| SHA y digest del insumo exacto | |
| Intervalo UTC (caduca al final) | |
| Rollback autorizado | |
| Decisión | ☐ Autorizo ☐ No autorizo ☐ Con cambios: |

## 9. Qué NO hace este expediente

No autoriza AWS, SSM, instancias ni PROD; no ratifica nada; no crea recursos; no
declara C8 acreditado; no sustituye el Full CI del SHA exacto; no simula un
suplente humano.

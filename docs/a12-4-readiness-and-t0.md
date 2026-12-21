# A12-4: criterios que le corresponden, IV-5, inventario de unidades y estimación de T0

**Estado al 2026-12-19 (≈11:50Z): registro de conciliación y estimación. No
autoriza ni ejecuta nada.** No modifica ningún criterio del contrato
(`docs/broker-unit-and-a12-window.md` §2.3–§2.6), no acredita A12-3 ni A12-4,
no declara C8 ni el canal pull acreditados. Sin BAB/BBR, sin mutaciones AWS.
Las lecturas AWS/SSH de este documento fueron de **solo lectura**.

Fuentes: `docs/a12-3-closure-act.md`, `docs/broker-unit-and-a12-window.md`,
`docs/c8-installed-evidence-and-bc-status.md`, `docs/l4-test-ssm-dossier.md`,
`docs/p10-independent-services-design.md`, código en `infra/host-agent/` y
evidencia local en `%TEMP%\opencode\l4-evidence\` (incluida la nueva
`iv5-20261219T1137Z\`).

## 1. Nomenclatura: «etapa» frente a «fila»

Dos numeraciones usan «A12-n» y se confunden:

| Término | Qué es | Dónde |
|---|---|---|
| **Etapa A12-3** | Tramo «emisión STS del broker (retry 2026-12-19)» | `a12-3-closure-act.md` |
| **Etapa A12-4** | La **ventana A-12** de sandbox (`T_MASK`…`T_CLOSE`), con enmascarado, observe y su cómputo | `c8-pending-authorizations-dossier.md` §5 (`ACT-A12-*`); este documento |
| **Fila A12-n del §2.6** | Criterio n de la tabla A12-1…A12-8 (A12-3 = «Espera cumplida», A12-4 = «Poller→señal→`.path`») | `broker-unit-and-a12-window.md` líneas 599-610 |

El acta de cierre ya lo dice en su §2 y N1: la **fila A12-3 del §2.6** («Espera
cumplida») **no** la cubre la etapa A12-3. Aquí se fija cuál criterio pendiente
va a cada etapa, sin alterar ninguno.

## 2. Qué criterios pendientes de la etapa A12-3 corresponden a la etapa A12-4

Criterio de reparto: un criterio es de A12-4 si **solo puede existir dentro de
`[T_MASK, T_CLOSE]`** (necesita SSM enmascarado, marcas de la ventana o una
publicación de slot posterior a `T_FLOW`). Es de A12-3 si es una **puerta previa
al broker** que se puede cerrar antes de abrir la ventana.

| # | Criterio pendiente | Cita | Etapa que lo cierra | Motivo |
|---|---|---|---|---|
| C-1 | Fila A12-3 del §2.6: `.path` y poller antes del `sleep`, ≥2 ciclos, publicación tras `T_FLOW`, `T_FLOW − T_MASK > 900 s` | `broker-unit…` línea 605; `closure-act` §2, N1 | **A12-4** | Requiere `T_MASK`/`T_FLOW`; no existen en los registros del retry |
| C-2 | `T_MASK` y `T_FLOW` (marcas; `T_FLOW ≥ T_MASK + 901 s`, referencia 1171 s) | `broker-unit…` §2.4.A, líneas 470 y 473 | **A12-4** | Son marcas de la ventana |
| C-3 | **Publicación del slot** `observe/host-health` aprobada, solo después de `T_FLOW` | `broker-unit…` §2.4 paso 4 (líneas 419-424) | **A12-4** | Solo tras `T_FLOW` (si se publicara antes, FAIL) |
| C-4 | `.path` armada **antes** del poller (`signal@sandbox.path` figura `inactive` en la lectura 11:38Z) | `broker-unit…` §1.6 y §2.4 paso 3; `closure-act` N1 | **A12-4** | Se arma dentro de la ventana, en `T_ARM` |
| C-5 | Filas A12-1, A12-2 (SSM `inactive`+`masked`, sin credenciales SSM/SSO) | `broker-unit…` líneas 603-604 | **A12-4** | Dependen de `T_MASK` |
| C-6 | Filas A12-4…A12-8 del §2.6 (poller→señal→`.path`, observe, SSM==0, reloj, stage) | `broker-unit…` líneas 606-610 | **A12-4** | Medición viva en ventana |
| C-7 | A12-6: CloudTrail `[T_MASK, T_CLOSE]`, dos exportaciones idénticas, `host_agent_a12.py` | `broker-unit…` §2.5, líneas 502-551 | **A12-4** | Se cuenta tras `T_CLOSE` |
| C-8 | Slot inicial `idle`/`suspended` y estado local vacío (**P-9**) | `broker-unit…` §1.2, línea 49 | **Puerta previa** (A12-3/A12-4) | Se prepara **antes** de la ventana; ver §5.1 |
| C-9 | N2: evento CloudTrail `AssumeRole` de la sesión `dbda02f3-…` | `closure-act` §4-N2, §8 | **A12-3** (lectura) | Cierra la emisión; no necesita ventana |
| C-10 | N4: readback IAM / `simulate-principal-policy` del rol `bakata-sbx-c8-broker` hacia PROD | `closure-act` §4-N4, §8 | **A12-3** (lectura) | Ídem |
| C-11 | N5: prueba negativa de la `Policy` de sesión; N6: negativos de peer (`SO_PEERCRED`) con arnés revisado | `closure-act` §4-N5, N6; `broker-unit…` §1.7, §4.1 AE-S | **A12-3 / AE-S** (previo a la ventana) | Puerta «Broker» de §2.3; se hacen con SSM aún activo (A-5 fuera de la ventana) |
| C-12 | N3: estado de SSM durante 02:14–02:29Z | `closure-act` §4-N3 | **No cerrable**; el retry no es evidencia de A12 | El agente estaba `active`; el SSM==0 se demuestra solo en A12-4 |
| C-13 | N7: acto firmado y P-10 homónimo; N8: descripción y hashes de unidades | `closure-act` §4-N7, N8 | N7: firma (`a12-final-signature-dossier.md`); N8: **cerrado en §4 de este documento** (hashes) | Administrativo |

**Conclusión del reparto.** De los 8 puntos abiertos del acta (N1…N8), **N1** y
la parte viva de **N3** son de A12-4; **N2** y **N4** se cierran con lecturas
previas; **N5** y **N6** son puertas previas con una emisión corta de sesión;
**N7** es firma; **N8** queda cerrado en §4. El contrato no se toca: ninguna
fila se reescribe ni se rebaja; solo se asigna a cada etapa.

## 3. IV-5 completada (lectura 2026-12-19T11:37–11:39Z)

IV-5 (`l4-test-ssm-dossier.md` línea 181): «enumeración de lo que aplicará al
nodo al registrarse: asociaciones de State Manager, Default Host Management,
Quick Setup, ventanas de mantenimiento, líneas base de parches»; PASS si
**ninguna aplica**.

**Qué estaba pendiente.** La lectura original (`L4a-iv5.txt`, ≈02:24Z del
2026-12-19) fue **previa** al registro del nodo y su consulta de líneas base
devolvió lista vacía (consulta con filtro de propietario no reproducible desde
los ficheros). Faltaba la verificación **sobre el nodo ya registrado**
(`mi-07ab148bcec2eab4d`, `ActivationId 5bc26f89-…`, registrado 05:02:43 hora
local = 10:02:43Z) y la enumeración completa de líneas base. Se conserva el
fichero original; no se reescribe.

Identidad de lectura: sesión SSO `CodexAdmin` (cuenta `765761474007`, us-east-1);
solo `get/list/describe`. Evidencia: `%TEMP%\opencode\l4-evidence\iv5-20261219T1137Z\`
(30 ficheros, incluidos `ra-trust-anchors.json` y `ra-profiles.json` de §4; `SHA256SUMS` SHA-256 `01f2feb37b5ab356c3db94e10ae2a3cd207bd660c949091ba6a06a99f553c671`).

| Comprobación | Llamada (solo lectura) | Resultado |
|---|---|---|
| Nivel de instancia gestionada | `ssm get-service-setting /ssm/managed-instance/activation-tier` | `standard` (Default) |
| Default Host Management | `get-service-setting …/default-ec2-instance-management-role` | `$None` (Default, sin cambios desde 2021) |
| Asociaciones State Manager | `ssm list-associations` | `[]` |
| Asociaciones efectivas del nodo | `describe-effective-instance-associations`, `describe-instance-associations-status` | `[]` / `[]` |
| Ventanas de mantenimiento | `describe-maintenance-windows` | `[]` |
| Quick Setup | `ssm-quicksetup list-configuration-managers` (la primera orden `quicksetup` no existe en este CLI y falló; no cuenta) | `[]` |
| Líneas base de parches | `describe-patch-baselines` (sin filtro) | 18 **gestionadas por AWS** (p. ej. `AWS-UbuntuDefaultPatchBaseline`); `--filters OWNER=Self` → `[]` (ninguna propia) |
| Grupos de parches / estado del nodo | `describe-patch-groups`, `describe-instance-patch-states` | `[]` / `[]` |
| Sincronización de datos de recursos | `list-resource-data-sync` | `[]` |
| Historial de órdenes / sesiones / automatizaciones del nodo | `list-commands --instance-id`, `describe-sessions --state History`, `describe-automation-executions` | `[]`, `[]`, `[]` |
| Cumplimiento | `list-compliance-items` (nodo) | `[]` |
| Reglas EventBridge | `events list-rules` | solo `ecs-managed-capacity-provider-rule` (ECS; no toca SSM) |
| Activación | `describe-activations` | 1 activación, `RegistrationLimit 1`, `RegistrationsCount 1`, **expirada** (05:27:40 local); etiquetas `bakata:temporary` |
| Rol del nodo | `iam get-role`, `list-attached-role-policies`, `list-role-policies` | `bakata-sbx-c8-ssm`; **0 políticas gestionadas**; 1 en línea `bakata-sbx-c8-ssm-node` |
| Trail | `cloudtrail describe-trails`, `get-trail-status` | `bakata-sbx-c8-ssm-trail`, `IsLogging=true`, `HasCustomEventSelectors=true` |

**Dictamen IV-5: PASS.** Ninguna asociación, ventana, política de Quick Setup,
Default Host Management ni grupo de parches aplica al nodo. Las líneas base
gestionadas por AWS existen en la cuenta pero **no se aplican sin** asociación,
ventana ni orden; no hay ninguna de las tres.

Precisiones obligatorias:

1. **Lectura puntual** (11:37Z). Debe repetirse **antes de `T_MASK`** (nunca
   dentro de la ventana): el colector clasifica cualquier llamada de gestión SSM
   como `unresolved` y `compare()` no tiene exención de solo lectura
   (`retry-classify-check.txt`). Las lecturas de hoy quedan **fuera** de toda
   ventana y no afectan a A12-6.
2. Esta lectura **no** prueba que el agente no vaya a contactar a SSM dentro de
   la ventana; eso es A12-1/A12-6 (A12-4).
3. La actividad `describe-*` sobre el nodo queda registrada en el trail
   retenido; es esperada y no es evidencia de A12.

## 4. Conciliación del inventario de unidades con su estado real

Los documentos fechados el 2026-12-18 dicen «no instaladas»; el sandbox las
tiene instaladas y tres activas desde 2026-12-19T02:14Z. **Los registros
originales se conservan sin editar**; este apartado y las adendas anexas los
concilian.

**Lectura 2026-12-19T11:38Z (solo lectura por SSH al sandbox `ip-172-26-6-183`):**

| Unidad | Lo que dicen los documentos | Estado real | Desde |
|---|---|---|---|
| `…sts-broker.socket` | `c8-installed-evidence` §3: «No / No; AE-1 pendiente» (2026-12-18); `Description` del fichero: «PROPOSAL, not installed» | instalada; `active`, `enabled=disabled` | 02:14:09Z |
| `…sts-broker.service` (+ drop-in `10-sandbox-target.conf`, 98 B) | ídem | instalada; `active`, `disabled` | 02:14:10Z |
| `…poller@sandbox.service` | `host-agent-operations-runbook.md` línea 19: «Units propuestas (no instaladas)» | instalada; `active`, `disabled` | 02:14:12Z |
| `…signal@sandbox.path` | ídem | instalada; `inactive`, `disabled` | — |
| `…executor@sandbox.service` | ídem | instalada; `inactive`, `disabled` | — |
| `…stage@sandbox.service` | `Description`: «PROPOSAL, not installed» | instalada; `inactive`, `disabled` | — |
| `…install@sandbox.service` | ídem | instalada; `inactive`, `static` | — |
| `amazon-ssm-agent` (deb) | (fuera del inventario del broker) | `active`, `enabled` | 11:00:21Z (reinicio de L4-e) |

Hechos adicionales de la misma lectura:

- Las **7 unidades** se instalaron el **2026-12-18T22:33:11Z** y su SHA-256 es
  **idéntico al del árbol del paquete** `/opt/bakata-host-agent/infra/host-agent/systemd/`
  (7 de 7; p. ej. `sts-broker.service` `639dbb4f…5771`, `poller@` `c37f52f8…1959`,
  `signal@.path` `83309df9…9392`). Esto **cierra el punto N8 en lo que toca a
  hashes**; el contenido del drop-in no se leyó.
- `systemctl list-unit-files 'bakata-host-agent*'`: 7 ficheros, ninguno
  `enabled`; `install@` es `static`.
- Roles Anywhere (lectura AWS, evidencia `ra-*.json`): el conjunto **sandbox**
  (`bakata-sbx-c8-broker`, ancla `ae246e60-…` y perfil, 900 s) está
  **`enabled=true`** y **no se revirtió** tras el retry; el conjunto **PROD**
  (`bakata-host-agent-broker` `9a2adb76-…` y perfil `…-bakata-prod-4gb`) sigue
  **`enabled=false`**. La nota del 2026-12-18 «anchor y perfil `enabled=false`»
  vale solo para PROD.
- **No hay unidades ni procesos de verifier/observer** (`ps` y
  `list-units --all`: sin coincidencias).
- El texto «PROPOSAL, not installed» de tres unidades (`sts-broker.socket`,
  `sts-broker.service`, `stage@.service`) es un **literal del fichero de unidad
  del repositorio** (`infra/host-agent/systemd/`), no un estado. Corregirlo exige
  un cambio de código y un paquete nuevo; **no se hace aquí** y se registra como
  texto residual.
- Lo que sí sigue siendo cierto de los documentos del 12-18: nada está
  *habilitado* (`enabled=disabled`) y A-12 no se ha ejecutado.

Adendas anexas (sin alterar el texto original): `docs/c8-installed-evidence-and-bc-status.md`
§7 y `docs/a12-3-closure-act.md` §10.

## 5. Estimación realista y viabilidad de T0 ≤ 14:56Z

Reloj de partida: ≈ 11:50Z; quedan **≈ 3 h 05 min** hasta 14:56Z. Las duraciones
son **juicio de ingeniería**, no mediciones; se señalan los puntos sin base.

### 5.1 Hallazgo H-1 que condiciona el calendario (no corregido aquí)

**La renovación de la sesión del poller no está garantizada tras 900 s.**
Evidencia:

- `host_agent_broker_client.py:445-460`: si el par de credenciales del slot
  existe y **está expirado**, `_ensure` lo rechaza **localmente, sin contactar al
  broker**; la limpieza es del broker (`:293-306`, comentario «BROKER-D7/D8/D9
  (pendiente Sol MAX)»). La renovación solo se pide con el par aún válido dentro
  del margen de 120 s (`REFRESH_MARGIN_SECONDS = 120`, `:38`).
- `host_agent_slot.py:33-36, 395-402`: cadencia normal 120 ± 15 s; ante
  `slot-unavailable` el sondeo usa **retroceso de 15 s hasta 900 s**, mayor que el
  margen.
- Registros del retry (`closure-act` V2/V4; journal 11:4xZ): última réplica
  idempotente **02:27:10Z** (4 s antes de abrirse el margen: 02:29:14 − 120 =
  02:27:14), siguiente ciclo **02:37:03Z** ⇒ `credentials-unavailable`; ninguna
  fila nueva del broker hasta 02:40Z. Es **coherente** con el camino de código
  anterior; **la causa no se confirmó experimentalmente.**

Consecuencia para A12-4: la espera `T_FLOW − T_MASK > 900 s` obliga al poller a
renovar al menos una vez **sin que exista slot que fije la cadencia de 120 s**
(C-8: sin slot `idle` el sondeo retrocede). Un ciclo fuera del margen deja la
sesión muerta hasta que alguien retire el par (`host_agent_credentials.py revoke`,
`broker-unit…` §1.9), y A12-3(fila)/A12-4(fila) fallarían. Con cadencia 120 ± 15 s
la probabilidad de **saltarse un margen de 120 s** es ≈ 3 % por sesión (cálculo
propio: `E[max(0, g−120)] / E[g]` con `g ~ U[105,135]`); con dos renovaciones en
la ventana, ≈ 6 % de riesgo de FAIL. **Mitigación sin código:** slot `idle`
publicado antes de `T_ARM` (P-9) y procedimiento de retirada registrado y
autorizado de antemano. **Solución real:** cambio de código + pruebas + Full CI +
paquete nuevo (invalida el SHA `094e1ac2` del acta A12-3). Decisión del propietario
(§5.4).

> **Nota — superado por H-1 (en rama, no integrado):** la corrección de código
> existe en `fix/h1-poller-renewal` (`docs/a12-h1-poller-renewal.md`): un par
> expirado pero íntegro pide sesión nueva al broker y el reintento tras un fallo
> de credenciales se acota a 120 s. Las cifras de ≈ 3 % / ≈ 6 % de este apartado
> son una cota inferior de un modelo (cadencia 120 ± 15 s, ciclo instantáneo) y no
> se contrastan con la ejecución observada (solo se conoce la brecha de 593 s);
> véase §5 de esa nota. Sigue abierto H-2 (registro `uncertain` sin
> autorrecuperación, BROKER-D9/D11). El texto original de este apartado no se
> altera. Requiere Full CI del SHA exacto y paquete nuevo antes de contar con ella.

### 5.2 Paquetes de trabajo

| WP | Contenido | Duración (juicio) | Depende de |
|---|---|---|---|
| A | Firma 1 del propietario (ratificación, C8-AMD-1, P-14, autorizaciones sin SHA) | 20–30 min | — |
| B | Programas verifier/observer (no existen), vectores positivos/negativos, `bci fast` | **3–5 h** | A (PA-1) |
| C | H-1: análisis y corrección con pruebas, o mitigación operativa | 1,5–3 h / 30 min | — |
| D | Full CI del SHA exacto + dictamen P-10 homónimo (revisión mecánica) | 45–90 min | B, C |
| E | Host atestador, identidades de lectura, usuario de observación (PA-7b) | 45–90 min | A; instalar el paquete tras D |
| F | K2 + registro/ancla/trust/pines + prueba R-6 (PA-2, 5, 3, 4, 6); incluye firma offline del propietario | 60–90 min | D, E |
| G | Publicación Control del slot/aprobación `observe/host-health`. `bakata_ops_pull_entry.py` cablea **solo `release.stage`**; no localicé un entrypoint de observe (búsqueda limitada a `scripts/` e `infra/ops-control/`) | 1–3 h (**sin base firme**) | A |
| H | Puertas C8 de `C8-AMD-1`: GA-3…GA-11 (regla de firewall, SSH, consola, bloqueo y restauración, recuperación con SSM enmascarado). `recover()` **no existe en el Host** (BC-2) | 2–3 h con el propietario presente | A |
| I | Previo a ventana: IV-5 de nuevo, A-5 negativos, N2/N4 (lecturas), N5/N6 (emisión corta) | 30–45 min | D |

Camino crítico (paralelizando C, E, G, H): **B → D → instalación → F → I**:
≈ 3–5 h + 0,75–1,5 h + 0,5 h + 1–1,5 h + 0,5–0,75 h = **6,5–9 h**.

### 5.3 Veredicto sobre T0 ≤ 14:56Z

`14:56Z` es una cota derivada (inferida aquí, no definida en `docs/`): caducidad
del sandbox **19:41Z** menos el peor caso posterior a `T0` — `T_CLOSE ≤ T0 + 3 h`
(`broker-unit…` línea 482), `T_COUNT ≥ T_CLOSE + 15 min`, 2–5 exportaciones de
300 s, acta y exportación a destino durable (L5 del dossier) — ≈ 4 h 45 min.

| Opción | Alcance | T0 más temprano realista | ¿≤ 14:56Z sin reducir garantías? |
|---|---|---|---|
| **O-1** Completa (A12-1…8 + E-INSTALL/E-ROLLBACK/E-CLOSEOUT, con servicios P-10) | Todo lo de §2.1 | Hoy no antes de ≈ 18:20–20:50Z (6,5–9 h) **y** BC-1 (install), BC-2 (`recover()`), BC-3 (closeout) siguen abiertos (`c8-installed-evidence…` §6.1): requiere desarrollo **adicional** de días | **No** |
| **O-2** Solo observe (AE-6a + AE-2; `ACT-A12-OBSERVE` excluye install/rollback/closeout) | A12-1…A12-8 íntegras; E-* **no** ejercidos ⇒ acreditación **solo de observe** (`broker-unit…` §2.10) | Los servicios P-10 **no** son necesarios para observe (verifier: rollback; observer: closeout). Cota recalculada: `T_CLOSE ≈ T0 + 1 h 15`, `T_COUNT +15`, exportaciones/acta/durable ≈ +55 ⇒ T0 ≤ ≈ 16:40Z con 35 min de margen. Con WP-C(mitigación), G, H, F-reducido (trust+ancla, sin K2) e I: **≈ 15:30–17:30Z** | **Improbable** (no hay holgura; G y H sin base firme) |
| **O-3** Completa con T0 ≤ 14:56Z | — | No hay forma de cerrar B, D y F en 3 h | **No** sin reducir garantías |

Reducciones que **harían** posible 14:56Z y que **no se recomiendan** porque
bajan garantías: firmar con las claves residentes en el host del ejecutor
(pierde SC-1); omitir Full CI del SHA o la revisión independiente; omitir las
puertas GA de C8-AMD-1; sustituir el recálculo del servicio por firma manual;
enmascarar SSM con el acta del ensayo ausente. Ninguna de ellas es compatible
con «cualquier FAIL o INCIERTO = no acreditado; se extiende la ventana, no se
baja el umbral» (`broker-unit…` línea 620).

### 5.4 Recomendación

1. **Sí cabe cumplir 14:56Z solo para las partes que no son la ventana:**
   Firma 1, PA-7b/PA-2 (si el programa ya estuviera revisado), IV-5 hecha,
   inventario conciliado, N2/N4 por lectura.
2. **La ventana no debe abrirse hoy con alcance completo.** Para no bajar
   garantías: pedir `ACT-SBX-EXTEND` (L5 del dossier; coste estimado ≈ USD 0,17
   por 24 h, **no verificado**) y fijar `T0` del 2026-12-20 con colchón
   nocturno; o, si el propietario prefiere hoy, acotar a **O-2** declarándolo
   por escrito (acreditación por alcance), con la salvedad de que 14:56Z queda
   en riesgo y el nuevo tope aproximado es 16:40Z.
3. Decidir H-1 antes del SHA que se cierra: corrección de código (SHA nuevo,
   repite la instalación del paquete, **no** repite el ensayo de emisión ya
   acreditado salvo para el SHA nuevo) o mitigación operativa aceptada (≈ 6 %
   de riesgo de FAIL de ventana).

### 5.5 Qué NO se repite (ensayos y comprobaciones ya acreditados)

| Ya hecho | Evidencia | Se repite solo si… |
|---|---|---|
| Emisión STS 900 s con `Policy` exacta (etapa A12-3, V1–V9) | `closure-act` §3 | cambia el SHA del paquete o el rol (CL-7.3) |
| Método L4 (a…e) y colector del conteo | `l4-test-ssm-dossier.md` §8.1, `run4`/`run5` | Nunca como evidencia de A12; **sí** `prove_instrument` **dentro** de la ventana (contrato P-4) |
| Independencia de claves (E1–E4) | `p10-verifier-observer-requirements.md` §1, §6 | cambia el registro |
| IV-5 | §3 de este documento | se repite **antes de `T_MASK`** (no dentro) |
| Hashes de unidades | §4 | cambia el paquete |

## 6. Qué NO hace este documento

No modifica criterios, no acredita A12-3/A12-4/C8, no autoriza mutaciones, no
corrige H-1, no escribe código, no toca AWS más allá de lecturas, no define
P-14 (ver `a12-final-signature-dossier.md` §3).

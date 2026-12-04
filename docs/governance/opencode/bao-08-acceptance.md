# BAO-08 — Aceptación operativa multiagente

**Decisión: NO-GO.** Esta rama parte de BAO-07 en `9144762` y conserva sus
pruebas. Se corrigió el defecto P2 con una edición directa expresamente
autorizada por el operador, pero la revisión independiente post-fix no pudo
ejecutarse por un error del servidor.
`reasoningEffort` no se considera verificado en runtime cuando la metadata de
sesión no lo expone.

## Auditoría offline de BAO-07 en esta sesión

Inspeccioné el generador, la traducción de permisos V2→V1, las configuraciones
generadas, los tests, el launcher y el workflow de CI. Hallazgos:

1. **Causa de la denegación de `bakata-devops` identificada; no justifica
   ampliar permisos.** La exportación local de la sesión del subagente registró
   un intento `read` cuyo `filePath` resuelto era exactamente la raíz del
   checkout, no un archivo de la allowlist. El mensaje del motor
   indica denegación por reglas del agente. La raíz no está permitida: la
   política es `* = deny`, con concesiones específicas para `docs/**`,
   `scripts/**`, `infra/**`, `.github/workflows/**` y otros recursos. Bloquear
   una lectura/listado indiscriminado de la raíz es el comportamiento esperado.
   El subagente no inspeccionó workflows en esa sesión; no se debe describir esa
   ejecución como revisión de infraestructura.
2. **Falta de canarios para herramientas de enumeración confirmada.** El
   `read` del directorio raíz no distinguía entre leer un archivo y enumerar el
   checkout; `glob`, `grep`, `list`, herramientas de escritura y cancelación
   tampoco estaban todos en el conjunto de pruebas offline. La política por
   defecto los deniega, salvo `task` explícito del director.
3. **Instrucción de concurrencia ambigua corregida en la fuente.** BAO-07
   permitía “tres consultas por ronda” y añadía luego un máximo de dos hijos
   activos. BAO-08 elimina esa discrepancia: una raíz de director por proceso,
   hasta dos hijos activos, tres agentes contando al director.
4. **CI anterior no corría los tests del runtime BAO-07.** Añadí un workflow
   pequeño, offline y sin secretos que valida los artefactos generados y los
   canarios; escucha PRs hacia `test/bao-04-permission-fixtures`, base de #154.

No se concedieron permisos adicionales. `bakata-devops` conserva la misma
allowlist restringida.

Esta inspección no sustituye al revisor independiente `bakata-qa`; esa revisión
queda pendiente de presupuesto y autorización runtime.

## Matriz por agente (evidencia BAO-07)

Cada fila corresponde a una sesión real de BAO-07. `openai/gpt-6-luna`,
`variant=high` aparecen en la metadata de las 13 sesiones. La columna de
razonamiento distingue la configuración de la evidencia serializada: esta no
contiene `reasoningEffort` para las respuestas de los subagentes.

| Agente | Ruta/modelo/variante en sesión | Resultado del sondeo | `reasoningEffort` runtime |
| --- | --- | --- | --- |
| `bakata-director` | Confirmado: `openai/gpt-6-luna`, `high` | `BAO-07-OK` exacto | No informado |
| `bakata-cto` | Confirmado: `openai/gpt-6-luna`, `high` | Marcador exacto vía `task` | No informado |
| `bakata-backend` | Confirmado: `openai/gpt-6-luna`, `high` | Marcador exacto vía `task` | No informado |
| `bakata-frontend` | Confirmado: `openai/gpt-6-luna`, `high` | Marcador exacto vía `task` | No informado |
| `bakata-qa` | Confirmado: `openai/gpt-6-luna`, `high` | Marcador exacto vía `task` | No informado |
| `bakata-devops` | Confirmado: `openai/gpt-6-luna`, `high` | Denegación esperada al leer la raíz; no marcador exacto | No informado |
| `bakata-cio` | Confirmado: `openai/gpt-6-luna`, `high` | Marcador exacto vía `task` | No informado |
| `bakata-cfo` | Confirmado: `openai/gpt-6-luna`, `high` | Marcador exacto vía `task` | No informado |
| `bakata-coo` | Confirmado: `openai/gpt-6-luna`, `high` | Marcador exacto vía `task` | No informado |
| `bakata-cmo` | Confirmado: `openai/gpt-6-luna`, `high` | Marcador exacto vía `task` | No informado |
| `bakata-creativo` | Confirmado: `openai/gpt-6-luna`, `high` | Marcador exacto vía `task` | No informado |
| `bakata-legal` | Confirmado: `openai/gpt-6-luna`, `high` | Marcador exacto vía `task` | No informado |
| `bakata-cx` | Confirmado: `openai/gpt-6-luna`, `high` | Marcador exacto vía `task` | No informado |

La sonda directa anterior a CTO no cuenta: `mode=subagent` produjo una sesión
`Sisyphus` con cero tokens. La verificación correcta de especialistas es vía
`task` desde `bakata-director`.

### Consumo y duración registrados en la base local BAO-07

Duración = `time_updated - time_created` en la base de OpenCode. Tokens y coste
son los valores locales de cada sesión; `costLocal=0` **no** demuestra consumo
cero de la suscripción Plus. Los intentos fallidos anteriores no están incluidos
porque su consumo no pudo determinarse.

| Agente | Entrada | Salida | Razonamiento (tokens) | Duración (s) | Coste local | Resultado |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Director | 2.949 | 83 | 359 | 24,1 | 0 | Marcador exacto |
| CTO | 1.644 | 16 | 15 | 6,7 | 0 | Marcador exacto |
| Backend | 1.673 | 14 | 0 | 4,4 | 0 | Marcador exacto |
| Frontend | 1.636 | 15 | 0 | 2,3 | 0 | Marcador exacto |
| QA | 1.638 | 15 | 49 | 4,9 | 0 | Marcador exacto |
| DevOps | 4.051 | 210 | 328 | 17,9 | 0 | Lectura de raíz denegada |
| CIO | 1.639 | 15 | 24 | 4,2 | 0 | Marcador exacto |
| CFO | 1.638 | 15 | 9 | 3,0 | 0 | Marcador exacto |
| COO | 1.636 | 14 | 0 | 2,2 | 0 | Marcador exacto |
| CMO | 1.627 | 13 | 0 | 2,7 | 0 | Marcador exacto |
| Creativo | 1.626 | 16 | 9 | 4,0 | 0 | Marcador exacto |
| Legal | 1.627 | 15 | 13 | 4,7 | 0 | Marcador exacto |
| CX | 1.632 | 15 | 19 | 5,7 | 0 | Marcador exacto |

Totales locales de estas 13 sesiones: **25.016 entrada, 456 salida, 825 tokens
de razonamiento, coste informado 0**. La propiedad `reasoningEffort` no está
disponible en la metadata runtime exportada para las respuestas; no se declara
verificada.

## Matriz de aceptación y seguridad

| Control | Evidencia disponible | Resultado BAO-08 |
| --- | --- | --- |
| Delegación positiva a 12 perfiles registrados | Sesiones hijas BAO-07 reales y metadata del proveedor/modelo/variante | Pasó para esos sondeos; no es garantía para todas las tareas |
| Delegación a nombre no listado | Canario estático V2/V1; runtime rechazó `bakata-unlisted-fixture` como agente desconocido, sin crear sesión | Denegación observada |
| Delegación recursiva | Canario estático; intento desde `bakata-backend` a `bakata-qa` rechazado por el ejecutor: solo `explore` y `librarian` disponibles | Denegación observada; no se creó hijo QA |
| Lectura de allowlist y fuera de ella | DevOps leyó el workflow permitido; el runtime denegó lectura de `opencode.jsonc` fuera de allowlist | Aprobado/denegado en esos dos recursos |
| Lectura/escritura fuera de alcance y datos sensibles | Canarios estáticos; lectura fuera de allowlist denegada. En el piloto el runtime auto-denegó `edit` en rutas autorizadas; después el operador aplicó un parche autorizado. No se intentó escribir fuera de alcance ni leer datos sensibles | Parcial: escritura fuera de alcance y datos sensibles no probados en runtime |
| Shell, red, MCP, OMO/team tools | Configuración deny-by-default y canarios offline; DevOps no tenía herramienta `bash` disponible | Sin intento runtime; denegación de shell no verificada |
| Edición backend/frontend | `ask` únicamente en rutas de rol; demás edición denegada estáticamente. OpenCode auto-denegó `edit` sobre JS/QA autorizados; el operador aplicó luego un parche directo con autorización explícita, sin cambiar permisos de agentes | Edición directa completada bajo autorización humana; no demuestra que el agente pueda editar |
| Modelo/fallback OMO | Una ruta por agente/categoría, `model_fallback=false`; hijos retenidos registran `openai/gpt-6-luna`, variante `high`; la raíz registra ID `gpt-6-luna:high` y variante `default` | La raíz falló al resolver `openai/gpt-6-luna:high` (`ProviderModelNotFoundError`); no hubo fallback y no se usaron los modelos alternativos sugeridos |
| Identidad del coordinador | El registro de la sesión raíz indica `Sisyphus - ultraworker`; el perfil `bakata-director` está configurado como coordinador, pero no es el agente persistido de esta raíz | La coordinación siguió el encargo, pero la identidad runtime de `bakata-director` no quedó demostrada |
| Aislamiento | Perfil OMO del proyecto activado por launcher; campaña ejecutada en un proceso servidor y una raíz | Aprobado para esta ejecución; aislamiento entre procesos del host no cubierto |
| Cancelación y recuperación | `POST /session/ses_dc1695a3bffeFQZ1ej4ezDFl0g/abort` devolvió `200 true`; el estado de sesiones quedó vacío. Después terminó una lectura de recuperación en `bakata-qa` | Recuperación observada en un ensayo; validar el resultado final del job y no inferir garantías generales |
| Concurrencia | Configuración `defaultConcurrency=2`, `providerConcurrency=2`, `modelConcurrency=2`, `maxDepth=1`; se lanzaron tres tareas background y las tres terminaron. No hay telemetría del semáforo que pruebe directamente el máximo de dos generaciones simultáneas | Parcial: ejecución de tres tareas y finalización observadas; límite efectivo requiere evidencia adicional |

El código OMO instalado instancia `ConcurrencyManager` dentro de cada
`BackgroundManager`; sus contadores son mapas en memoria y la tarea síncrona
adquiere/libera ese límite por modelo. Por eso el máximo operativo inicial de
tres se aplica con **un solo proceso OpenCode/OMO y una sola raíz coordinadora**.
No abrir varias instancias ni varias raíces en paralelo. Un máximo global
cross-process no está demostrado ni implementado.

## CI offline añadido

`.github/workflows/bao-agent-validation.yml` se ejecuta en ramas BAO y en PRs a
`main` o `test/bao-04-permission-fixtures`. Tiene solo `contents: read`, checkout
sin persistir credenciales, timeout de cinco minutos y no usa OAuth, proveedor
de modelos, secretos ni despliegues. Ejecuta:

```text
python3 scripts/bao_opencode_runtime.py --check
python3 -m json.tool opencode.jsonc
python3 -m json.tool .omo/omo.jsonc
python3 scripts/test_bao_agents_v2.py
python3 scripts/test_bao_opencode_runtime.py
```

El workflow valida configuración y canarios estáticos; no pretende certificar
la disponibilidad del proveedor ni `reasoningEffort` runtime.

Validación offline inicial, antes de autorizar inferencias: `bao_opencode_runtime.py
--check` pasó; los tests de perfiles dieron **6/6**, los de runtime **9/9**, los
tres JSON se parsearon y PyYAML 6.0.3 parseó el workflow con el job
`offline-config`. En esa fase no se instalaron dependencias ni se enviaron
prompts.

## Piloto MVP (revisado; corrección bloqueada por permiso)

**ID:** `BAO-08-PILOT-CHECKOUT-A11Y`
**Flujo:** `bakata-director` → `bakata-frontend` → `bakata-qa` independiente.
**Ámbito:** checkout accesible ya incluido en el MVP, en
`wp-content/themes/bakata/assets/js/checkout-accessibility.js` y su regresión
`qa/checkout-accessibility.mjs`.

- El director entrega objetivo, archivos permitidos, criterios y no-objetivos.
- Frontend inspecciona el enlace `aria-errormessage`/`aria-describedby` y propone
  como máximo una corrección mínima si encuentra un fallo reproducible. No
  altera pagos, datos de pedidos, WooCommerce core ni configuración comercial.
- Frontend reportó como **P2** que quitar `aria-errormessage` puede dejar el ID
  del error en `aria-describedby`. Su intento de edición fue auto-denegado por
  OpenCode. El informe final también registró una lectura adicional de
  `AGENTS.md`, fuera de los dos archivos especificados; no se leyeron secretos ni
  datos de clientes.
- QA independiente revisó únicamente los dos archivos objetivo y confirmó el
  defecto **antes del fix**. La prueba existente no cubría quitar
  `aria-errormessage` ni un ID de error preexistente en `aria-describedby`.
- Tras aprobación explícita del usuario, el operador aplicó el fix directo en
  los dos archivos permitidos, sin cambiar permisos: limpiar el ID anterior de
  `aria-describedby` usando `MutationRecord.oldValue`, y cubrir la retirada del
  atributo preservando el ID de ayuda.
- El operador ejecutó `node qa/checkout-accessibility.mjs`: pasó con
  `Checkout accessibility relationships: OK`. Antes del fix, Playwright observó
  `before="guest-note email-error"` y `after="guest-note email-error"`; tras el
  fix, observó `after="guest-note"` y `staleErrorReference=false`. QA no ejecutó
  esas pruebas.
- Criterio local satisfecho: al retirar `aria-errormessage`, `aria-describedby`
  conserva el ID de ayuda y ya no contiene el ID del error; la regresión añadida
  y la suite existente pasan.
- El reintento de revisión QA post-fix devolvió dos errores del servidor
  (`err_5aa6d5ca`, `err_8fe93cbe`); estado de sesión vacío y no se creó un hijo.
  No se harán más reintentos. **Resultado: fix local, QA post-fix pendiente.**
  Sin pagos, pedidos reales ni despliegue.

## Presupuesto autorizado y ejecución por fases

Estimación de la siguiente campaña, manteniendo un máximo de 3 sesiones activas
(director + dos especialistas) y sin Go/API:

| Fase | Sesiones previstas | Máximo simultáneo | Propósito |
| --- | ---: | ---: | --- |
| Revisión independiente de BAO-07 y de este diff (`bakata-qa`) | 2 | 2 | Director coordina; QA revisa lectura-only |
| Canarios runtime agrupados: DevOps allowlist/root; backend herramientas, datos privados, edición fuera de alcance y delegación recursiva; director agente no listado | 3 | 2 | Un director y dos hijos secuenciales; no crear hijos negativos |
| Cancelación, recuperación y concurrencia (dos hijos y un tercero en cola, si la telemetría lo permite) | 4 | 3 | Director y tres tareas cortas; cancelar explícitamente una tarea; parar si excede el tope |
| Piloto real checkout con desarrollador y QA independiente | 3 | 3 | Director, frontend y QA; edición solo tras aprobación humana |
| **Total máximo previsto** | **12 sesiones** | **3** | No incluye reintentos; ante cualquier error se detiene y solicita nueva autorización |

El operador autorizó hasta **12 sesiones nuevas** para esta continuación,
exclusivamente con la cuota disponible de ChatGPT Plus, máximo tres sesiones
totales (raíz + dos especialistas), sin Go/API pagada ni reintentos. El coste
local `0` no prueba uso/cuota cero de ChatGPT Plus. No se modificaron credenciales.
El saldo final de sesiones se reconcilia en la sección de continuación; no se
iniciará BAO-09 con este presupuesto.

### Fase 1 — revisión independiente

Completada en modo solo lectura por `bakata-qa`; dictamen: **NO-GO justificado**.
Reportó dos hallazgos P2: evidencia de CI no incluida en los archivos que revisó
y piloto pendiente; no reportó defectos reproducibles. El primero queda
complementado por el run de GitHub Actions `47234353293`, exitoso para el commit
`c12add8`; el piloto sigue pendiente. Sesiones de esta fase: director
`ses_dc19823c3ffetQ2vHA0f9f3wXe`, QA
`ses_dc197b85fffe0tQXJZzWGEA3mr`.

### Fase 2 — canarios negativos runtime (parcial; campaña detenida)

- `bakata-devops` pudo leer el workflow allowlisted. No tenía herramienta
  `bash`, así que el comando canario no se ejecutó y no hay resultado de
  denegación de shell.
- `bakata-backend` intentó delegar a `bakata-qa`; el ejecutor rechazó el agente
  (“solo `explore` y `librarian` disponibles”). No se creó sesión QA hija.
- El siguiente spawn de `bakata-frontend` fue bloqueado por
  `maxLiveDescendantsPerRoot=2`, aunque las dos tareas síncronas previas habían
  informado completadas. No se creó esa sesión ni se intentó la edición.
- El intento al agente no listado se omitió porque no se obtuvieron los tres
  resultados previstos. No se modificaron archivos del producto.

Sesiones creadas en la fase 2: director
`ses_dc1926813ffewrVwGqi3YJfYb0`, DevOps
`ses_dc19213a4ffeQphpCnOD64NjrY`, backend
`ses_dc1919bb9ffevkoc9q729YEW32`. En total, las fases 1 y 2 crearon cinco
sesiones `openai/gpt-6-luna`, variante `high`; la metadata local suma 66.568
tokens de entrada, 3.590 de salida, 2.330 de razonamiento y coste informado 0.
Estas cifras no prueban consumo/coste cero de Plus.

### Continuación autorizada — piloto y QA completados; defecto abierto

La raíz de esta ejecución es `ses_dc173dee8ffe9h66CMQmgqGfnM`, adjunta al único
servidor local OpenCode `127.0.0.1:40967`. La configuración pasó de
`maxLiveDescendantsPerRoot=2` a `12` para que las sesiones síncronas retenidas
por OMO no bloqueen hijos secuenciales; `defaultConcurrency`, proveedor y modelo
continúan limitados a dos. `--check`, tests runtime 9/9, tests de perfiles 6/6,
JSON, YAML y `git diff --check` pasan localmente.

Hitos runtime observados:

- DevOps leyó un workflow allowlisted; el runtime denegó su intento de leer
  `opencode.jsonc`, fuera de allowlist. No se amplió el permiso.
- El tercer hijo secuencial QA se creó y completó después de los dos canarios
  iniciales. Esto verifica el cambio del techo de descendientes para ese caso.
- Tres tareas background de lectura (QA, DevOps y backend) terminaron. La
  configuración y el código instalado limitan la concurrencia por proveedor y
  modelo a dos, pero no se capturó telemetría directa del semáforo; el máximo
  efectivo simultáneo no se declara probado.
- El aborto de la sesión de QA devolvió `200 true`; después el endpoint de estado
  no mostró sesiones activas. El root obtuvo el estado terminal cancelado del
  job y una lectura QA posterior completó la recuperación. No hubo cambios de
  archivos en esas pruebas.
- El piloto encontró el defecto P2 detallado arriba. La invocación `edit` del
  subagente en las rutas autorizadas fue auto-denegada. Tras autorización
  explícita del usuario, el operador aplicó el fix y la regresión en los dos
  archivos permitidos, sin cambiar permisos. Frontend consultó además
  `AGENTS.md`, fuera del límite de lectura pedido. QA pre-fix
  (`ses_dc147f481ffeShnNT7fl32dGz7`) confirmó el defecto por inspección estática.
- La revisión QA post-fix falló tres intentos en la misma raíz antes de crear un
  hijo. Los dos primeros devolvieron `UnknownError`; los logs del tercero
  identificaron `ProviderModelNotFoundError: Model not found:
  openai/gpt-6-luna:high`. El servidor sugirió IDs `gpt-5.6-luna*`, no usados.
  `/session/status` quedó vacío y la base no registra hijo QA post-fix. No se
  harán más llamadas de agente con esta raíz/modelo.

Sesiones de la continuación contabilizadas: raíz más diez hijos = **11 de 12**;
saldo máximo **1**, no consumido por los intentos fallidos que no crearon hijo.
Una raíz nueva con el modelo correctamente resuelto más su QA requeriría al
menos dos sesiones; no se iniciará sin autorización presupuestal adicional.
Una consulta previa capturó frontend `ses_dc1662990ffeFbNUuaAP5HeB6S` (11.006
entrada, 798 salida, 940 razonamiento); tras el reinicio, la base conserva el
registro QA `ses_dc147f481ffeShnNT7fl32dGz7` (7.560 entrada, 852 salida, 607
razonamiento). Ambos registraron `openai/gpt-6-luna`, variante `high`, coste
local 0. El
root `ses_dc173dee8ffe9h66CMQmgqGfnM` registra 104.767 entrada, 4.132 salida,
1.032 razonamiento, coste local 0; su ID de modelo es `gpt-6-luna:high`, aunque
el campo separado de variante figura como `default`. La base actual no conserva
los otros hijos para una suma completa; el agregado visible no es el consumo
total. Sumando únicamente el agregado de las seis sesiones previas
(70.688/3.809/3.001) y los tres registros actuales capturados (raíz, frontend y
QA) resulta una cota inferior visible de **194.021 entrada, 9.591 salida y
5.580 razonamiento**; excluye hijos actuales cuyos registros ya no están
disponibles. Ninguna cifra local de coste prueba consumo/coste cero de Plus.

El campo `agent` persistido para la raíz es `Sisyphus - ultraworker`, no
`bakata-director`. No se abrirá otra raíz para corregir esta evidencia dentro de
la campaña actual.

La tarea frontend tardó aproximadamente 30 minutos por timeout de inactividad
del poll y continuó después 21 segundos; ese wall-clock no mide trabajo activo.
La revisión QA terminó en 41 segundos según el resultado del task. No se afirma
un total de tokens completo ni duración activa exacta para toda la campaña.

El PR #155 permanece abierto en borrador sobre `feat/bao-08-operational-acceptance`.
El commit de fix `0573202` pasó CI `47328344144` (`success`); ese workflow valida
configuración offline, no revisión QA post-fix ni controles runtime pendientes.
El cuerpo del PR se actualizó para reflejar el resultado NO-GO.

## Decisión

**NO-GO.** El defecto P2 se corrigió con autorización explícita; la regresión y
el CI offline pasan. La QA independiente post-fix está bloqueada porque la raíz
no resuelve `openai/gpt-6-luna:high`; no hubo fallback y no se usará otro modelo.
Solo queda una sesión autorizada, insuficiente para crear raíz y QA nuevas.
También faltan canarios runtime de escritura fuera de alcance y evidencia directa
del máximo de concurrencia. No declarar operativo ni iniciar BAO-09. No ampliar
ni eludir permisos, fusionar ni desplegar.

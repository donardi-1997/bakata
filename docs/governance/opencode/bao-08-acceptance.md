# BAO-08 — Aceptación operativa multiagente

**Decisión actual: NO-GO / aceptación runtime incompleta.** Esta rama parte de
BAO-07 en `9144762` y conserva sus pruebas. No se iniciaron inferencias para
BAO-08: se completó primero la revisión offline y se requiere autorización de
presupuesto antes de cualquier sesión nueva. `reasoningEffort` no se considera
verificado en runtime cuando la metadata de sesión no lo expone.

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
| Delegación a nombre no listado | Canario estático V2/V1; no hay intento runtime | Runtime pendiente de autorización |
| Delegación recursiva | Canario estático: especialistas no tienen permiso `task`; no hay intento runtime | Runtime pendiente de autorización |
| Lectura de allowlist | Reglas y canarios offline | Aprobado estáticamente; lectura runtime por probar |
| Lectura/escritura fuera de alcance y datos sensibles | Canarios offline; denegación runtime de raíz observada | Runtime negativo completo pendiente |
| Shell, red, MCP, OMO/team tools | Configuración deny-by-default y canarios offline | Aprobado estáticamente; intento runtime pendiente |
| Edición backend/frontend | `ask` únicamente en rutas de rol; demás edición denegada estáticamente | Aprobado estáticamente; no se provocó una edición runtime |
| Modelo/fallback OMO | Una ruta por agente/categoría, `model_fallback=false`, doctor local previo | Sin fallback declarado; falla inducida runtime no probada |
| Aislamiento | Perfil OMO del proyecto activado por launcher; hashes globales sin cambio en BAO-07 | Evidencia previa; no cubre varios procesos del host |
| Cancelación y recuperación | Procedimiento documentado; OMO sincroniza `session.abort` al finalizar tareas. Un padre previo no pudo reanudarse por CLI y devolvió error genérico | Ensayo controlado pendiente |
| Concurrencia | Configuración `modelConcurrency=2`, `providerConcurrency=2`, `maxDepth=1`, 2 descendientes por raíz; una pareja BAO-07 se solapó | Dos hijos observados. No es un semáforo distribuido entre procesos |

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

Validación local de esta rama: `bao_opencode_runtime.py --check` pasó; los tests
de perfiles dieron **6/6**, los de runtime **9/9**, los tres JSON se parsearon y
PyYAML 6.0.3 parseó el workflow con el job `offline-config`. No se instalaron
dependencias ni se enviaron prompts.

## Piloto MVP preparado (no ejecutado)

**ID:** `BAO-08-PILOT-CHECKOUT-A11Y`
**Flujo:** `bakata-director` → `bakata-frontend` → `bakata-qa` independiente.
**Ámbito:** checkout accesible ya incluido en el MVP, en
`wp-content/themes/bakata/assets/js/checkout-accessibility.js` y su regresión
`qa/checkout-accessibility.mjs`.

- El director entrega objetivo, archivos permitidos, criterios y no-objetivos.
- Frontend inspecciona el enlace `aria-errormessage`/`aria-describedby` y propone
  como máximo una corrección mínima si encuentra un fallo reproducible. No
  altera pagos, datos de pedidos, WooCommerce core ni configuración comercial.
- No se escribe hasta aprobación humana de cada operación `edit` que solicite
  OpenCode. Toda edición queda en la rama/worktree del piloto.
- QA recibe el diff final sin participar en su implementación, busca regresiones
  de labels, mensajes nativos, errores dinámicos, privacidad y alcance, y pide al
  operador ejecutar `node qa/checkout-accessibility.mjs` más los checks
  pertinentes. QA no puede editar ni ejecutar shell.
- Criterio de salida: bug reproducible corregido y prueba aprobada, o “no change”
  justificado si el comportamiento existente ya satisface los criterios. Sin
  envío de checkout, pagos, pedidos reales ni despliegue.

## Autorización necesaria antes de runtime

Estimación de la siguiente campaña, manteniendo un máximo de 3 sesiones activas
(director + dos especialistas) y sin Go/API:

| Fase | Sesiones previstas | Máximo simultáneo | Propósito |
| --- | ---: | ---: | --- |
| Revisión independiente de BAO-07 y de este diff (`bakata-qa`) | 2 | 2 | Director coordina; QA revisa lectura-only |
| Canarios runtime agrupados: DevOps allowlist/root; backend herramientas, datos privados, edición fuera de alcance y delegación recursiva; director agente no listado | 3 | 2 | Un director y dos hijos secuenciales; no crear hijos negativos |
| Cancelación, recuperación y concurrencia (dos hijos y un tercero en cola, si la telemetría lo permite) | 4 | 3 | Director y tres tareas cortas; cancelar explícitamente una tarea; parar si excede el tope |
| Piloto real checkout con desarrollador y QA independiente | 3 | 3 | Director, frontend y QA; edición solo tras aprobación humana |
| **Total máximo previsto** | **12 sesiones** | **3** | No incluye reintentos; ante cualquier error se detiene y solicita nueva autorización |

Las sesiones anteriores son una estimación para solicitar presupuesto, no
autorización para ejecutarlas. Puede reducirse el plan o autorizarse por fases.
El coste local `0` de sesiones anteriores no prueba uso/cuota cero de ChatGPT
Plus. No se modifican credenciales ni se usa OpenCode Go/API.

## Decisión

**NO-GO operativo por ahora.** Las rutas de los 13 agentes y la delegación
positiva sintética tienen evidencia BAO-07, y la causa de la denegación DevOps
es compatible con el deny-by-default esperado. Faltan pruebas negativas runtime,
ejercicios de cancelación/recuperación, límite entre sesiones, revisión
independiente, piloto y autorización de presupuesto. No declarar operativo ni
fusionar automáticamente.

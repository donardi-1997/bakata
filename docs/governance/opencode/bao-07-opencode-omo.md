# BAO-07 — OpenCode + OMO activation

**Estado: configuración de proyecto preparada; ejecución multiagente pendiente.**
OpenCode cargó los 13 perfiles y la inspección local resolvió el
modelo/variante/razonamiento configurados. Tras reautorizar OAuth y obtener
confirmación del operador de que corresponde a ChatGPT Plus, una sonda sintética
de `bakata-director` respondió con metadatos efectivos correctos. La siguiente
sonda (`bakata-cto`) terminó con código 1 y sin respuesta. Se autorizó un único
intento diagnóstico; también terminó con error de servidor genérico. No se
probaron los demás agentes/delegación. Mantener el equipo NO OPERATIVO hasta
diagnosticar el fallo y completar las verificaciones pendientes.

## Inventario auditado

| Elemento | Evidencia / estado |
| --- | --- |
| OpenCode | `1.18.30`; usa el esquema V1 (`agent`, `prompt`, `permission`, `bash`/`task`). |
| OMO | Plugin `oh-my-openagent`/OMO `5.1.92` cargado; `5.1.90` también está en caché. El comando standalone `omo` no está disponible. |
| Proveedores autenticados | `opencode auth list` mostró OpenAI OAuth y OpenCode Go API; no se inspeccionaron ni copiaron almacenes de credenciales. La lista no demuestra qué cuenta/límite atiende una solicitud. |
| Modelo solicitado | `opencode models openai` incluye `openai/gpt-6-luna` en el catálogo local. El ID incluye el proveedor real `openai`; no sustituir por `opencode/gpt-6-luna`. |
| Configuración preexistente | La global de OpenCode y `~/.omo/omo.jsonc` se conservaron. Antes de esta configuración no aparecían los perfiles `bakata-*` y las rutas/modelos efectivos eran distintos. |
| Perfil BAO-04 | Se toma `agents.v2.json` del checkout basado en `test/bao-04-permission-fixtures`, que incluye las correcciones de permisos del PR #144. |

La presencia del ID en el catálogo y de OAuth no demuestra por sí sola el
enrutamiento; ahora existe una respuesta sintética que confirma una solicitud
real del director a través de `openai`.

Inspección sin inferencia, desde este worktree: `opencode agent list` enumeró
los 13 perfiles. `opencode debug agent <nombre>` resolvió para cada uno
`providerID: openai`, `modelID: gpt-6-luna`, `reasoningEffort: high` y
`variant: high`. Canarios evaluados sobre la lista de permisos efectiva de los
13 perfiles pasaron: denegación de bash, accesos externos, secretos/reportes QA
y ediciones fuera de alcance; delegación del director a los 12 nombres y
denegación de un agente no listado; ediciones de backend/frontend en `ask`.
Esto comprueba configuración/permisos resueltos localmente, no la ejecución de
una llamada, una delegación real ni el metadato retornado por OpenAI.

## Revisión de PR relacionados

Consulta efectuada el 2026-12-03. Los cinco PR siguen abiertos y ninguno tiene
revisión registrada en GitHub al momento de la consulta.

| PR | Contenido / decisión para BAO-07 |
| --- | --- |
| #139 | Base de gobernanza BAO-01; revisar como dependencia separada. |
| #141 | 13 perfiles opt-in en formato V2; esa forma no es directamente compatible con OpenCode 1.18.30. Esta rama adapta los perfiles a V1. |
| #142 | Arquitectura de Agent Hub independiente; no es dependencia de la activación local. |
| #143 | Contratos/fixtures offline BAO-02; útil para el flujo de trabajo, sin cambios requeridos para las rutas de modelos. |
| #144 | Auditoría estática de permisos, apilada sobre #141; incorpora correcciones que esta rama conserva, incluida la denegación explícita de reportes QA en la raíz. |

Esta rama nace de `test/bao-04-permission-fixtures` para conservar el trabajo de
#144. El PR de BAO-07 debe dirigirse a esa rama mientras #144 siga abierto; no
fusionar ninguno de ellos sin aprobación independiente.

## Perfiles, modelo y permisos

El generador `scripts/bao_opencode_runtime.py` deriva los 13 agentes de BAO-04,
sin mantener una segunda copia de los prompts:

- Traduce `system` a `prompt`, `permissions` a `permission`,
  `shell` a `bash` y `subagent` a `task`.
- Usa el singular `agent` de OpenCode V1 y conserva prompts, descripciones,
  modos, pasos y orden de reglas.
- Fija `model: openai/gpt-6-luna`, `variant: high` y
  `reasoningEffort: high` en **los 13 perfiles**, incluido `bakata-director`.
- Deja `bakata-director` como `primary`, seleccionable por el operador, sin
  cambiar `default_agent`.
- Mantiene denegación general y permisos de ruta/rol estrechos de BAO-04.
  No concede shell, acceso externo, MCP, `call_omo_agent` ni `teammate`.
  Los especialistas no pueden delegar; los cambios backend/frontend siguen
  requiriendo aprobación en las rutas permitidas.
- Rechaza reglas que no pueda representar en V1 en vez de ampliarlas o
  descartarlas silenciosamente.

El test offline compara decisiones V1/V2 sobre canarios sintéticos para cada
perfil y cubre secretos, datos privados, `.git`, SQL, uploads, reportes QA,
delegación permitida y denegada, y ediciones fuera de alcance.

## Enrutamiento OMO y concurrencia

`.omo/omo.jsonc` es configuración **del proyecto**. En OMO 5.1.92, los bloques
legacy `"[opencode]"` del usuario tienen precedencia sobre las rutas base del
proyecto; por eso se usa el perfil `bakata-gpt6-luna-high`. El launcher BAO lo
selecciona con `OMO_PROFILE` solo para ese proceso y restaura la variable al
salir. No cambia la configuración global.

- 14 agentes OMO definidos por el esquema instalado: `OpenCode-Builder`,
  `atlas`, `build`, `explore`, `hephaestus`, `librarian`, `metis`, `momus`,
  `multimodal-looker`, `oracle`, `plan`, `prometheus`, `sisyphus` y
  `sisyphus-junior`.
- 9 rutas de categorías disponibles en OMO 5.1.92: `artistry`, `deep-high`,
  `deep-low`, `quick`, `ultrabrain`, `unspecified-high`, `unspecified-low`,
  `visual-engineering` y `writing`. Se usan los nombres canónicos
  `deep-high`/`deep-low`; OMO migra el alias heredado `deep` a `deep-low`.
- Cada ruta declara directamente `model: openai/gpt-6-luna`, `variant: high` y
  una única entrada en `models[]` para sustituir cadenas globales heredadas al
  activar el perfil BAO. OMO materializa las cadenas de agentes y elimina el
  `variant` escalar; por eso el único elemento del agente lleva también el
  sufijo `:high`, que su parser de modelo convierte al parámetro HIGH. Las
  categorías fijan tanto `variant: high` como `reasoning: high`. El plugin
  OpenCode tiene `model_fallback: false`, sin degradación automática. En los 13
  perfiles nativos de OpenCode se mantienen además `variant: high` y
  `reasoningEffort: high`.
- Los ajustes del plugin OpenCode —`model_fallback`, `background_task` y
  `team_mode`— están bajo el bloque `[opencode]` del perfil, exigido por el
  esquema unificado OMO 5.1.92. `background_task` limita a 2 trabajadores por
  proveedor/modelo, profundidad 1 y 2 descendientes vivos. `team_mode` queda
  explícitamente desactivado: sus herramientas forman una superficie de
  permisos separada que requiere revisión explícita antes de habilitarla. El
  prompt del director limita a dos hijos activos en una sesión de trabajo
  normal.

El gestor de tareas en segundo plano limita a dos trabajadores, pero no hay un
semáforo global demostrado sobre todas las sesiones ni sobre cualquier uso del
`task` estándar de OpenCode. El objetivo operativo es director + hasta dos hijos
(tres agentes), con una sola sesión coordinadora y sin tareas externas
simultáneas; el tope global duro queda pendiente de verificación. Los canarios
de permisos rechazan `team_create`, `team_task_create` y `team_send_message`.

**Diagnóstico de esquema resuelto (configuración local, sin inferencia):** el
primer inicio avisó que `model_fallback`, `background_task` y `team_mode` no
eran claves válidas en la raíz OMO. El bundle instalado confirma que pertenecen
al bloque heredado del plugin OpenCode, `[opencode]`; el formato unificado OMO
mantiene allí ese bloque y las rutas de agentes/categorías en formato moderno.
El generador emite la misma ruta escalar y de un elemento para que coincidan
las rutas de ejecución y de diagnóstico; marca las migraciones como satisfechas
porque la salida ya usa el formato esperado. Usa los nombres canónicos
`deep-high`/`deep-low`.

Evidencia de configuración y una sonda real, aislada:

- `opencode debug config --print-logs --log-level DEBUG` terminó con código 0,
  sin rechazo de claves/migración. El hash del `.omo/omo.jsonc` no cambió, no
  se crearon backups adicionales y las configuraciones globales de OpenCode y
  OMO siguieron iguales a sus hashes previos.
- `scripts/validate_bao_omo.ps1` pasó con el perfil BAO: OMO doctor informa
  configuración válida, 11 rutas builtin de agente con
  `openai/gpt-6-luna:high` y 9 categorías con `openai/gpt-6-luna (high)`.
  Las 14 rutas de agente declaradas se verifican además estáticamente. En las
  líneas de agentes, el texto entre paréntesis que doctor añade corresponde al
  requisito builtin, no al sufijo; el parser OMO convierte `:high` en la
  variante solicitada.
- `scripts/start_bao_opencode.ps1 run --agent bakata-director --format json ...`
  produjo una respuesta. `opencode export <sesión> --sanitize` confirmó en el
  mensaje asistente `providerID=openai`, `modelID=gpt-6-luna` y `variant=high`;
  registró `reasoningEffort=null`, 2.949 tokens de entrada, 83 de salida, 359
  de razonamiento y coste local reportado 0. La respuesta incluyó el marcador
  sintético `BAO-07-OK`. Esto verifica el director para esta solicitud, no el
  resto de agentes ni todas las respuestas futuras.
- La sonda siguiente de `bakata-cto` salió con código 1. Su exportación
  sanitizada contiene el mensaje del usuario, pero no mensaje asistente ni
  metadatos de modelo. El primer colector no conservó el stderr original.
- Con autorización del operador se realizó un solo intento diagnóstico de
  `bakata-cto`; terminó con `UnknownError: Unexpected server error. Check
  server logs for details.` No se repitió. Los otros 11 perfiles y la
  delegación siguen sin prueba real.

El primer intento, anterior a la reautorización, había fallado con
`Token refresh failed: 401`; después el director sí completó. No se modificaron
credenciales ni se seleccionó OpenCode Go/API. La causa del fallo de `bakata-cto`
sigue indeterminada; no se puede atribuir a cuota, autenticación o configuración
sin más evidencia. La inspección de las líneas locales de log asociadas solo
mostró inicialización; no la causa del error. No se hizo delegación real ni se
midió concurrencia. El coste/uso de los intentos fallidos no se afirma.

## Instalación y validación reproducibles

Desde la raíz de un checkout limpio:

```powershell
python -B scripts/bao_opencode_runtime.py --install
python -B scripts/bao_opencode_runtime.py --check
python -B scripts/test_bao_agents_v2.py
python -B scripts/test_bao_opencode_runtime.py
.\scripts\validate_bao_omo.ps1
```

`--install` crea únicamente `opencode.jsonc` y `.omo/omo.jsonc` del proyecto.
Antes de escribir, crea un respaldo fuera del repo bajo
`%LOCALAPPDATA%\Temp\opencode\bakata-private-backups\`, con ACL limitada a la
cuenta Windows actual. Copia configuraciones de OpenCode/OMO si existen; excluye
deliberadamente almacenes `auth.json`/`service.json`. No sobrescribe archivos
existentes con contenido distinto; si hay una colisión, se detiene para revisión
manual. No cambia archivos globales, proveedores, plugins, credenciales, MCP ni
AWS y no realiza solicitudes de inferencia.

`--check` compara ambos archivos generados byte por byte con sus fuentes y
valida JSON. `validate_bao_omo.ps1` selecciona el perfil del proyecto durante
el proceso, ejecuta OMO doctor y comprueba sus rutas efectivas sin mostrar
configuración privada ni enviar prompts. Los tests estáticos son sintéticos;
ninguno sustituye la prueba real del proveedor.

## Inicio, pausa, supervisión y reanudación

El techo presupuestario acordado es el uso disponible de la cuenta ChatGPT Plus;
no usar API pagada, créditos comprados ni OpenCode Go. Antes de la primera
inferencia aislada hay que verificar que el provider `openai` resuelva por OAuth
de Plus y fijar el prompt sintético. Abrir la TUI y ejecutar listados/doctor no
envía solicitudes; una tarea sí genera una inferencia.

Para iniciar siempre con el perfil OMO BAO (no abrir `opencode` directamente,
porque usaría los overrides globales del usuario):

```powershell
.\scripts\start_bao_opencode.ps1
```

Esto abre la TUI con `bakata-director` como agente primario explícito; no
modifica el agente predeterminado ni la configuración global. El launcher fija
`OMO_PROFILE=bakata-gpt6-luna-high` para ese proceso y restaura el valor previo
al salir. La tecla `Tab` permite cambiar entre agentes primarios. Para una
sesión de una sola tarea, pasar argumentos al launcher; eso **sí** envía una
solicitud:

```powershell
.\scripts\start_bao_opencode.ps1 run --agent bakata-director "tarea sintética autorizada"
```

- **Pausar/cancelar:** `Esc` cancela la generación actual; `Ctrl+C` detiene la
  TUI. No dejar tareas en segundo plano activas al cerrar.
- **Supervisar:** revisar la TUI y los mensajes de sus sesiones hijas;
  `opencode session list` enumera sesiones y `opencode stats --models` muestra
  uso/coste registrado localmente. No compartir logs o exportaciones sin
  revisarlos por datos privados.
- **Reanudar:** `.\scripts\start_bao_opencode.ps1 --session <ID> --agent
  bakata-director` o `.\scripts\start_bao_opencode.ps1 --continue --agent
  bakata-director`; confirmar el proyecto y el estado antes de enviar otro
  mensaje para conservar el perfil OMO BAO.
- **Detener el equipo:** cancelar generación, comprobar que no quedan tareas
  hijas activas en la sesión y salir. El apagado de team-mode puede requerir
  cerrar sus miembros desde el flujo de OMO antes de salir.

No enviar credenciales, pedidos, datos de clientes o secretos a la prueba. Usar
un checkout limpio y fixtures sintéticos. Detenerse si el agente/modelo,
razonamiento, permisos efectivos, coste o límite de concurrencia no coinciden.

## Criterios pendientes para declarar operativo

El estado sigue siendo **NO OPERATIVO / NO VERIFICADO** hasta que, con presupuesto
aprobado y en un entorno aislado, se documenten todos estos puntos:

1. Diagnosticar el error de servidor de `bakata-cto` antes de reanudar pruebas.
   Reanudar solo con OAuth Plus, sin cambiar a OpenCode Go/API; detenerse ante
   cualquier error de cuota o discrepancia de modelo.
2. Una delegación real y acotada de `bakata-director` a dos especialistas
   nombrados; rechazo de agente no listado y de delegación recursiva.
3. Evidencia del proveedor por solicitud que confirme el ID real
   `openai/gpt-6-luna` y razonamiento HIGH para los 13 agentes/rutas usados.
   No inferir estos datos solo de la configuración.
4. Conteo observado de concurrencia (máximo dos hijos más coordinador) y
   registro del uso/coste, sin exponer contenido sensible.
5. Revisión independiente de permisos y aceptación del operador.

Hasta entonces, queda prohibido describir a los perfiles como operativos.

## Flujo de desarrollo del equipo

1. Abrir un GitHub Issue por tarea, con ID, objetivo, archivos permitidos,
   dependencias, criterios de aceptación, pruebas, presupuesto autorizado,
   riesgos y evidencia. Mantener fuera de Issues secretos y datos de clientes.
2. Crear una rama por Issue y un worktree aislado. Usar `main` como base para
   trabajo independiente; apilar sobre el PR padre solo cuando exista una
   dependencia directa explícita. No compartir working tree ni asignar dos
   agentes a los mismos archivos.

   Ejemplo independiente:

   ```sh
   git worktree add .worktrees/bao-123-example -b feat/bao-123-example origin/main
   ```

   Para una tarea que dependa de un PR, usar su rama como punto de partida y
   declarar esa dependencia en el Issue y en `--base` del PR hijo.
3. El director divide tareas atómicas y delega hasta dos especialistas a la vez.
   Cada agente recibe alcance permitido, fixtures sintéticos y aceptación
   observable. El revisor independiente no es quien implementó el cambio.
4. Ejecutar pruebas/lint/CI requeridos en el worktree. Revisar diff, permisos,
   archivos generados y secretos antes de commit/push; el pipeline no debe
   desplegar ni realizar pagos para validar este trabajo.
5. Abrir PR ligado al Issue, indicar base y dependencias, listar evidencia y
   bloqueos, solicitar revisión independiente y esperar checks. No fusionar sin
   aprobación humana.
6. Tras aceptar el PR, cerrar el Issue y worktree mediante el flujo normal de
   Git. Registrar decisión, fallos y siguiente tarea en el Issue/backlog.

## Backlog priorizado del MVP

El estado completo y los gates comerciales están en
[`docs/mvp-rc-checklist.md`](../../mvp-rc-checklist.md). Prioridad operativa:

| Prioridad | Trabajo | Gate de salida |
| --- | --- | --- |
| P0 | Aprobar presupuesto, dueño, alcance y evidencia para el smoke test BAO-07. | Pruebas de modelo/delegación aprobadas; no cambiar credenciales. |
| P1 | Provisionar staging privado e independiente, con propietario, acceso mínimo, backup/restore, alertas y rollback. | No usar AWS/DNS/secrets hasta autorización separada; healthcheck y restore aprobados. |
| P1 | Elegir pasarela y validar checkout completo en sandbox, webhooks firmados, idempotencia, cancelación/reembolso y conciliación. | Aprobación de propietario/Finanzas; no pagos reales. |
| P1 | Revisar catálogo por SKU: fuente/licencia, proveedor, stock/frescura, coste, margen neto, tarifas y devoluciones. | Aprobación Comercial/Operaciones antes de publicar productos. |
| P2 | Mantener Dropi/Dropify desactivados hasta revisar contrato, versión, TLS, HPOS/Blocks y sandbox. | Adaptador y pruebas de compatibilidad aprobados por separado. |
| P2 | Cerrar escaneo de dependencias/secretos, pruebas con tecnología asistiva, RPO/RTO y rollback de migraciones. | Hallazgos corregidos y evidencia repetible en CI/staging aislado. |
| P3 | Definir la decisión comercial y los controles de producción. | Aprobaciones escritas de propietario, Legal, Operaciones y revisores; fuera del alcance de BAO-07. |

**Producción: NO-GO.** Ningún elemento de este backlog autoriza despliegues,
compras, pagos, cambios de AWS, publicación de productos ni fusiones.

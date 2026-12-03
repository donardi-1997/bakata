# BAO-07 — OpenCode + OMO activation

**Estado: configuración de proyecto preparada; ejecución multiagente pendiente.**
No se inició una inferencia ni se hizo una llamada a proveedor. OpenCode cargó
los 13 perfiles y su inspección local resolvió el modelo/variante/razonamiento
configurados; eso no demuestra qué usó una solicitud real. No declarar el
equipo operativo hasta completar el smoke test aislado con presupuesto aprobado.

## Inventario auditado

| Elemento | Evidencia / estado |
| --- | --- |
| OpenCode | `1.18.30`; usa el esquema V1 (`agent`, `prompt`, `permission`, `bash`/`task`). |
| OMO | Plugin `oh-my-openagent`/OMO `5.1.92` cargado; `5.1.90` también está en caché. El comando standalone `omo` no está disponible. |
| Proveedores autenticados | OpenAI OAuth y OpenCode Go API; no se inspeccionaron ni copiaron almacenes de credenciales. |
| Modelo solicitado | Catálogo local: `openai/gpt-6-luna`. El ID incluye el proveedor real `openai`; no sustituir por `opencode/gpt-6-luna`. |
| Configuración preexistente | La global de OpenCode y `~/.omo/omo.jsonc` se conservaron. Antes de esta configuración no aparecían los perfiles `bakata-*` y las rutas/modelos efectivos eran distintos. |
| Perfil BAO-04 | Se toma `agents.v2.json` del checkout basado en `test/bao-04-permission-fixtures`, que incluye las correcciones de permisos del PR #144. |

La presencia del ID en el catálogo y de autenticación no demuestra que una
solicitud funcione ni que el proveedor respete el esfuerzo HIGH. No se envió una
solicitud para comprobar disponibilidad, metadatos de respuesta, uso o coste.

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

`.omo/omo.jsonc` es una configuración **del proyecto**; OMO 5.1.92 la carga
después de la configuración de usuario. Todas las rutas enumeradas usan un
solo modelo y esfuerzo alto:

- 14 agentes OMO definidos por el esquema instalado: `OpenCode-Builder`,
  `atlas`, `build`, `explore`, `hephaestus`, `librarian`, `metis`, `momus`,
  `multimodal-looker`, `oracle`, `plan`, `prometheus`, `sisyphus` y
  `sisyphus-junior`.
- 8 categorías built-in del esquema instalado: `artistry`, `deep`, `quick`,
  `ultrabrain`, `unspecified-high`, `unspecified-low`, `visual-engineering` y
  `writing`.
- Cada ruta especifica `openai/gpt-6-luna`, `reasoning: high`,
  `reasoningEffort: high`, `variant: high`, distribución secuencial y una
  lista de un solo modelo. `model_fallback` es `false` y `fallback_models`
  está vacío: no se permite degradación automática a otro modelo.
- `background_task` limita a 2 trabajadores por proveedor/modelo, profundidad
  1 y 2 descendientes vivos. `team_mode` queda explícitamente desactivado: sus
  herramientas forman una superficie de permisos separada que requiere revisión
  explícita antes de habilitarla. El prompt del director limita a dos hijos
  activos en una sesión de trabajo normal.

El gestor de tareas en segundo plano limita a dos trabajadores, pero no hay un
semáforo global demostrado sobre todas las sesiones ni sobre cualquier uso del
`task` estándar de OpenCode. El objetivo operativo es director + hasta dos hijos
(tres agentes), con una sola sesión coordinadora y sin tareas externas
simultáneas; el tope global duro queda pendiente de verificación. Los canarios
de permisos rechazan `team_create`, `team_task_create` y `team_send_message`.

**Diagnóstico pendiente:** el primer inicio del plugin imprimió un aviso de
migración para el archivo OMO del proyecto; el validador de migraciones marcó
`model_fallback`, `background_task` y `team_mode` como claves no reconocidas,
aunque están en el esquema TypeScript instalado de OMO 5.1.92. La migración no
se aplicó. Los hashes de las configuraciones globales OpenCode y OMO siguieron
idénticos al respaldo privado tras la inspección. No se concluye que las rutas
OMO estén efectivas: resolver este diagnóstico o validar el enrutamiento de OMO
sin inferencia es un gate anterior a la prueba facturable.

## Instalación y validación reproducibles

Desde la raíz de un checkout limpio:

```powershell
python -B scripts/bao_opencode_runtime.py --install
python -B scripts/bao_opencode_runtime.py --check
python -B scripts/test_bao_agents_v2.py
python -B scripts/test_bao_opencode_runtime.py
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
valida JSON. Los tests son offline y sintéticos. No sustituyen la inspección de
la configuración efectiva final ni las pruebas del proveedor.

## Inicio, pausa, supervisión y reanudación

**No iniciar solicitudes hasta aprobar explícitamente el presupuesto de
inferencia y acordar el alcance de la prueba.** La apertura de la TUI y los
comandos de listado no están diseñados para generar respuestas del modelo; enviar
una tarea sí puede generar consumo facturable.

Después de la aprobación, desde este proyecto:

```powershell
opencode --agent bakata-director
```

Esto abre la TUI con el director como agente primario explícito; no modifica el
agente predeterminado del usuario. La tecla `Tab` permite cambiar entre agentes
primarios. Para una sesión de una sola tarea también existe
`opencode run --agent bakata-director "..."`, que **sí** envía una solicitud.

- **Pausar/cancelar:** `Esc` cancela la generación actual; `Ctrl+C` detiene la
  TUI. No dejar tareas en segundo plano activas al cerrar.
- **Supervisar:** revisar la TUI y los mensajes de sus sesiones hijas;
  `opencode session list` enumera sesiones y `opencode stats --models` muestra
  uso/coste registrado localmente. No compartir logs o exportaciones sin
  revisarlos por datos privados.
- **Reanudar:** `opencode --session <ID> --agent bakata-director` o
  `opencode --continue --agent bakata-director`; confirmar el proyecto y el
  estado antes de enviar otro mensaje.
- **Detener el equipo:** cancelar generación, comprobar que no quedan tareas
  hijas activas en la sesión y salir. El apagado de team-mode puede requerir
  cerrar sus miembros desde el flujo de OMO antes de salir.

No enviar credenciales, pedidos, datos de clientes o secretos a la prueba. Usar
un checkout limpio y fixtures sintéticos. Detenerse si el agente/modelo,
razonamiento, permisos efectivos, coste o límite de concurrencia no coinciden.

## Criterios pendientes para declarar operativo

El estado sigue siendo **NO OPERATIVO / NO VERIFICADO** hasta que, con presupuesto
aprobado y en un entorno aislado, se documenten todos estos puntos:

1. Resolver el aviso de migración de OMO y demostrar que las rutas de agentes y
   categorías del proyecto se cargan efectivamente, sin editar la configuración
   global ni debilitar permisos.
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

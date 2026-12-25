# BCI — Bakatá Continuous Integration

> **Histórico.** Registro de cómo se construyó. Comandos: [commands.md](commands.md). Lo que CI ejecuta hoy es `.github/workflows/ci.yml`.

La implementación BCI principal se integró mediante PR #160 el 2026-12-05 a
las 18:03:46Z (merge commit `1e784e39`), acción realizada por `donardi-1997`,
no por este trabajo. Esta rama de seguimiento añade el control serial opcional,
su comparador y evidencia; no despliega ni altera la protección de rama.
`checks` sigue siendo el único gate obligatorio de Full CI y debe pasar para
el SHA exacto que se integre.

## Evidencia y comparación

- Baseline PR CI previo al cambio: run `47504673628`, SHA
  `256f38ce01c850fad51e4906629c2b9e0d4d0d4c`, 475 s (7m55s) end-to-end;
  job `checks` 471 s / 7.85 runner-minutes, estimate 8 rounded job-minutes.
  Resultado exitoso; cachés/flakiness sin marcadores anteriores quedan como
  no medidos. Datos sanitizados: [`bci-before-change.json`](bci-before-change.json).
- PR #160 inicial: run `47528142555`, falló en 2m58s por fixtures `/tmp`
  producidos en un runner/job distinto. No es una medición de rendimiento
  comparable ni evidencia de mejora.
- Full CI de consolidación: run `47543286080`, SHA
  `88dbf858ca4c09d48973e413825c1661e73c7ef6`, falló porque `browser_catalog`
  necesitaba el snapshot `/tmp/bakata-home.html` de otro job y `browser_commerce`
  necesitaba una página de política sembrada solo en `browser_catalog`. Se
  corrigió regenerando ambos fixtures dentro de sus jobs consumidores; este run
  tampoco se usa para comparar rendimiento.
- Full CI tras aislar esos fixtures: run `47544208723`, SHA
  `4723e07c9bd288958dded15051939901fb4df885`, llegó al test del carrito pero
  falló porque el producto destacado esperado se creaba solo en `browser_catalog`.
  Se añadió ese producto sintético al setup local del carrito; tampoco es una
  medición comparable.
- En el PR run `47547067600`, SHA
  `e1424bdd46eb3c840240388134d28979cb4b52a3`, falló el job `store_runtime`:
  la prueba BIF actualizada requiere pasar preview/challenge al roundtrip WP.
  Se cambió el consumidor al fixture `fixture-bif-experiment.py --review-roundtrip`;
  ese intento tampoco se usa para comparar rendimiento.
- Full CI exitoso: run `47547668899`, SHA
  `5439f52f349326ea38060301944a424870bf3ec9`, los seis lanes y el gate `checks`
  en `success`. El elapsed observado fue 242 s (4m02s), cola 0 s; runner time
  agregado 749 s (12m29s) y estimación de 16 minutos redondeados por job. Son
  estimaciones de asignación, no datos de facturación.
- Segundo Full CI exitoso: run `47549294699`, SHA
  `91fc6e53e91a5f8af48708d622735f86c4d818fe`, los mismos seis lanes y
  `checks` en `success`. El elapsed fue 216 s (3m36s), cola 0 s; runner time
  agregado 750 s (12m30s) y estimación de 16 minutos redondeados por job.
- Entre ambos runs, los marcadores BuildKit registraron dos misses de fixture y
  dos hits del scheduler. Muestra n=2: elapsed p50 observado de 229 s y p95 de
  242 s; son descriptivos, no una tendencia estable. No hubo retries fallidos,
  pero `flaky_rate` queda sin estimar.
- Una ejecución fallida nunca cuenta como aceptación ni como medición de
  rendimiento. La muestra final sí es exitosa, pero no es una comparación
  estrictamente equivalente al baseline: `main` añadió después los gates BPR
  y cambió el conjunto de pruebas.

El baseline histórico sanitizado y reproducible del 2-dic está en
[`bci-baseline-2026-12-02.json`](bci-baseline-2026-12-02.json). Ese conjunto
anterior mide `created_at`→`updated_at`, incluye cola/orquestación y no contiene
timestamps por job ni caché. No confundirlo con runner-minutes facturados.

| Muestra | Run/SHA | Resultado | Elapsed | Runner observado |
|---|---|---|---:|---:|
| Antes, exitoso | `47504673628` / `256f38c…` | success | 475 s | 471 s; 8 min/job estimados |
| PR #160 inicial | `47528142555` / `4b5fcb6…` | failure | 178 s | inválido para comparar ahorro |
| Consolidación inicial | `47543286080` / `88dbf85…` | failure | — | defectos de aislamiento de fixtures |
| Aislamiento de producto | `47544208723` / `4723e07…` | failure | — | fixture destacado faltante en carrito |
| Después, Full CI exitoso | `47547668899` / `5439f52…` | success | 242 s | 749 s; 16 min/job estimados |
| Después, Full CI exitoso | `47549294699` / `91fc6e5…` | success | 216 s | 750 s; 16 min/job estimados |

El elapsed bruto del baseline (475 s) supera ambos runs posteriores (242/216 s),
pero el runner agregado posterior fue mayor (749/750 s frente a 471 s). Es una
descripción, no una afirmación causal de ahorro: no son equivalentes porque
`main` incorporó gates BPR y cambió la cobertura.

La comparación preliminar en el run `47554101595`, SHA
`ed0be5730e67a7789280a7b10701820c990dd87c`, completó ambas fases y sus gates
con éxito, intento 1 y cola 0 s. La fase paralela tardó 201 s (3m21s), con
741 runner-seconds (12.35 min; 14 minutos/job redondeados). El replay serial
tardó 730 s (12m10s), con 712 runner-seconds (11.87 min; también 14
minutos/job redondeados). Son 529 s de diferencia en elapsed y 29 runner-seconds
menos en el replay, sin ahorro en la estimación por job. Ambos resultados
incluyen los mismos seis lanes en el SHA del control; `checks` y el gate serial
también pasaron. Evidencia sanitizada: [`bci-controlled-run-47554101595.json`](bci-controlled-run-47554101595.json).

Esta primera pareja usó el inventario de 67 steps de ese SHA. `main` añadió
después dos contratos offline (BAO y AWS), por lo que no se debe atribuirle
tiempos de la cobertura actual de 69 steps. Además, el replay ocurrió después
del paralelo y pudo aprovechar cachés compartidas: los marcadores BuildKit
fueron fixture miss 1/scheduler hit 1 en ambas fases, pero no miden todas las
cachés. Esta pareja sirve como historial de la cobertura de 67 steps, no de la
cobertura actual.

La pareja controlada actual está en el run
[`47556839494`](https://github.com/donardi-1997/bakata/actions/runs/47556839494),
SHA `ab5765d41a2db7eb9adf01b240400892ffde6912`, intento 1. Los seis lanes
paralelos, `checks`, los seis lanes seriales y `serial_control_gate` terminaron
con éxito. Ambos modos incluyen los 69 steps requeridos y el `checks`
obligatorio; cola observada: 0 s. Evidencia sanitizada:
[`bci-controlled-run-47556839494.json`](bci-controlled-run-47556839494.json).

| Fase | Elapsed hasta el gate | Runner observado | Estimación redondeada por job |
|---|---:|---:|---:|
| Paralela + `checks` | 225 s (3m45s) | 735 s (12.25 min) | 14 min |
| Serial + `serial_control_gate` | 757 s (12m37s) | 738 s (12.30 min) | 16 min |

El replay tardó 532 s más en elapsed (3.36×); el runner agregado difirió solo
3 s a favor del paralelo. Estas cifras no son facturación: la estimación
redondeada por job fue 14 vs. 16 min. Marcadores BuildKit en cada fase:
fixture miss 1, scheduler hit 1. El replay ocurre después del paralelo y puede
aprovechar cachés compartidas; los marcadores no miden todas las cachés.
Muestra n=1: no se estiman flakiness ni p50/p95 poblacionales, y no se atribuye
causalidad.

El Full CI de 69 steps cumplió el objetivo <5 min; no alcanzó el objetivo
orientativo <3 min. `python scripts/bci.py fast` pasó localmente en Windows en
2.18 s con Node 22.23.5; incluyó 76 tests BCI, inventario de seguridad y
Compose config. Es una muestra única, no p50/p95. También pasó `actionlint`
1.7.12 local. Los 47 tests BPR pasaron en Linux/Python 3.12. El arranque local
aislado de WordPress/MariaDB llegó a healthy y `/wp-login.php` respondió HTTP
200; se retiró únicamente el proyecto y los volúmenes temporales de prueba. No
se tocaron los otros proyectos Docker. Full CI y `checks` deben seguir pasando
en el SHA final del PR.

## BCI-01/05/06 — Full CI paralelo y gate

`ci.yml` conserva el contexto requerido `checks` y separa seis lanes aislados:

| Job | Cobertura |
|---|---|
| `offline_contracts` | Contratos PHP/Python/JS, lockfiles, seguridad, lint, suites BBA/BIF/BPR, Dropify offline y fixtures sintéticos compartidos dentro del mismo job. |
| `backup_restore` | Backup/restore desechable obligatorio en runner/proyectos propios. |
| `store_runtime` | Scheduler y snapshot relacionados, bootstrap WooCommerce, contratos y pruebas CRUD/runtime que comparten estado. |
| `browser_admin` | Su propia tienda, usuario efímero y fixtures operativos/admin regenerados dentro del runner consumidor. |
| `browser_catalog` | Su propia DB para catálogo vacío→poblado, privacidad/analytics, homepage/footer y cart. |
| `browser_commerce` | Su propia DB para shop, producto, carrito, checkout y aislamiento de cuenta/pedidos. |

Cada lane usa volúmenes/puertos/proyecto Compose de runner aislado; nunca se
transfieren bases, usuarios ni fixtures por `/tmp` entre jobs. El manifiesto
[`required-step-manifest.json`](required-step-manifest.json) conserva la
lista de steps previos y las nuevas pruebas BBA/BIF/BPR de `main`;
`scripts/bci_parallel.py --check` rechaza omisiones, jobs condicionalmente
omitidos, dependencias ausentes, gates no estrictos y la reintroducción de CD.
El manifiesto fija también el SHA-256 del workflow completo para que los cambios
de comandos o dependencias requieran una actualización y revisión explícitas.

`checks` siempre evalúa resultados exactos de todos los jobs obligatorios y
falla por ausencia, `skipped`, `cancelled` o cualquier resultado distinto de
`success`. El `deploy_dev` histórico fue retirado de `main` porque el nodo
heredado sirve tráfico público; este workflow no reintroduce CD ni permisos
OIDC. No se cambió la protección de rama ni se aprovisionó AWS.

El mismo `ci.yml` incluye seis jobs `serial_*` y el gate
`serial_control_gate`, activables solo por dispatch manual con el prefijo
reservado `serial-control-`. El primer replay depende del `checks` paralelo y
los siguientes forman una cadena; el gate requerido sigue siendo siempre el
paralelo. Los artefactos del replay tienen nombres separados para evitar
colisiones. El contrato valida igualdad de steps/comandos, configuración de
runner y dependencias (normaliza únicamente el prefijo de esos artefactos).

El restore drill continúa requerido en Full CI. Lighthouse permanece
diagnóstico no bloqueante, separado en el workflow nocturno. El test de
inteligencia Python completo también corre en `bci-nightly.yml`.

## BCI-02 — Selección por impacto (asesoría conservadora)

`scripts/bci_impact.py` clasifica documentación, tema y suites browser conocidas.
Flujos, seguridad, infraestructura, plugins, scripts, dependencias, cambios
mixtos, rutas desconocidas, diff vacío/invalidado y fallos de historial caen a
`mode=full`. `scripts/bci.py affected` ejecuta Fast local para planes conocidos;
un plan `full` despacha Full CI. Ninguna salida del planner puede saltar suites,
aprobar merges ni autorizar despliegues. Full CI sigue obligatorio para todo PR.

## BCI-03/04 — Integridad y cachés

- npm: lockfile versionado, versiones exactas, tarballs HTTPS del registry
  aprobado e integridad SHA-512; `npm ci --ignore-scripts`, sin cachear
  `node_modules`.
- Chromium: caché de Playwright exacta por OS/arquitectura/lockfile, solo se
  publica desde `main` protegido; las PR usan su ámbito normal de GitHub Cache.
- BuildKit: override solo CI, scope versionado por proyecto, imágenes base por
  imagen; no se mezcla con Compose local ni con artefactos/secretos.
- Python: el lock usado por el coordinator conserva SHA-256 y Dockerfile/
  Compose principales conservan digests. No hay cache pip porque el camino
  obligatorio no instala esos requirements en el host; una cache no debe
  sustituir hashes ni producir otra fuente de dependencias.
- La suite de dashboard research se migró de `npm install --package-lock=false`
  al mismo action con lock y Playwright fijado.

Las métricas informan hit/miss explícitos; un cache miss no se reporta como hit.
Los caches guardan solo paquetes/binarios de terceros, nunca secretos, DB,
perfiles de browser o `node_modules`.

## BCI-07/08 — Restore, workflows y cancelación

El inventario anterior mantenía tres workflows BCI shadow separados. Sus
controles de lockfile, security, release NO-GO, actionlint y negative control
se incorporaron a `offline_contracts`; los workflows duplicados y el parity
shadow fueron retirados para evitar otra espera sin gate. No se retiraron las
suites de producto ni el workflow especializado de Dropify.

Los workflows de PR usan concurrencia por workflow/ref y cancelan únicamente
PRs obsoletos. Main, ejecución manual/no-PR, restore requerido y despliegue
activo no se cancelan. Actionlint y el inventario de seguridad verifican todos
los workflows/acciones locales con pins SHA; la validación estática no prueba
la configuración efectiva de AWS/IAM ni provenance.

## BCI-09 — Comandos operativos

`AGENTS.md` contiene los mismos comandos para OpenCode, Codex y BBA:

| Comando | Acción |
|---|---|
| `python scripts/bci.py fast` | Comprobaciones locales rápidas; sin levantar la tienda. |
| `python scripts/bci.py affected` | Plan modular asesor; Full CI ante ambigüedad/ámbito compartido. |
| `python scripts/bci.py affected --plan-only` | Muestra el plan sin despachar CI. |
| `python scripts/bci.py full` | Despacha y espera el workflow autoritativo del ref actual. |
| `python scripts/bci.py control` | Medición manual: Full CI obligatorio y luego replay serial de los mismos seis lanes. |
| `python scripts/bci.py nightly` | Despacha suite extendida y Lighthouse diagnóstico en `main`. |

El CLI liga cada despacho a un `bci_request_id` visible en el run-name para
esperar la ejecución correcta, no simplemente "la última de la rama". Antes
del despacho rechaza un checkout sucio, captura el SHA remoto del ref y, si el
ref es la rama actual, exige que coincida con el `HEAD` local. Comprueba además
que el run seleccionado ejecutó ese SHA y que el ref no avanzó durante Full CI.
Requiere GitHub CLI autenticado para `full`/`nightly`.

## BCI-10 — Medición reproducible

Recolección read-only de run IDs conocidos (incluye timestamps de job y de
intentos y SHA ejecutado; no exporta actores, tokens ni logs):

```sh
python3 scripts/bci_collect_metrics.py 47504673628 --output /tmp/bci-before.json
python3 scripts/bci_metrics.py /tmp/bci-before.json
```

En PowerShell usar `python` en lugar de `python3`. El resumen reporta duración
total p50/p95, cola p50/p95, duración/job p50/p95, resultados, intentos,
reintentos que fallaron antes de pasar, marcadores reales de caché y runner
seconds/minutes estimados. `billable_runner_minutes_estimate` redondea cada job
por separado; no reemplaza la factura, que depende de plan, SO, mínimos y
uso incluido. Sin timestamps/intentos suficientes el valor queda `null`, no
se inventa un cero. No afirmar reducción con run fallido o con muestras
incomparables.

Para el par contenido en una ejecución de `control`, recolectar su run ID con
`bci_collect_metrics.py` y resumir fases con
`python scripts/bci_compare_control.py <run-sanitizado.json>`. El comparador
verifica SHA, éxito de los 14 jobs, cadena serial no solapada y ausencia de
reintentos; mide cada fase desde el primer lane hasta su gate e informa runner
seconds/minutes y marcadores de caché por grupo.

Para un control serial sobre la misma revisión, `python scripts/bci.py control
--ref <branch>` despacha el `ci.yml` ya registrado con un identificador reservado
`serial-control-*`. Primero completa los seis lanes paralelos y el `checks`
obligatorio; solo entonces ejecuta los seis lanes seriales en runners/jobs
aislados y encadenados uno por uno. El contrato `scripts/bci_parallel.py
--check` exige que los steps/comandos y su configuración de runner/timeout
coincidan con el lane paralelo, salvo el prefijo separado de los artefactos.
`serial_control_gate` usa el mismo
gate fail-closed, pero nunca puede satisfacer el check requerido `checks`.
Registrar duración de ambas fases, cola, marcadores de caché y fallos: el replay
serial empieza después de la fase paralela y puede aprovechar cachés ya
calentadas, por lo que elapsed/runner-seconds no prueban por sí solos mejora
causal ni ahorro facturado.

## BCI-11 — Alternativas de runner

Ver [evaluación de runners](runner-options.md). Mantener GitHub-hosted por
ahora: las opciones AWS no se aprovisionan sin costos reales, perfil de cola y
autorización; Lightsail de desarrollo queda expresamente fuera de CI.

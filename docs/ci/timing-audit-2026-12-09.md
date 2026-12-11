# Auditoría de tiempos CI/CD — 2026-12-09

Datos obtenidos con `gh run view <id> --json jobs` sobre corridas exitosas de la
misma clase de runner (`ubuntu-24.04`, GitHub-hosted). Duraciones redondeadas en
segundos; las horas son UTC. No se modificó ningún workflow para esta auditoría.

Reproducir una corrida:

```powershell
python scripts\bci.py ci-audit 48386635934 --steps
python scripts\bci.py ci-audit 48390892012 --compare 48386635934 --output .cache\bakata\ci-audit.json
```

`dev_ci_audit.py` solo lee datos con `gh`; nunca despacha ni cancela workflows.

## Full CI (`ci.yml`)

Corrida base: **48386635934** (main, success), 19:30:14 → 19:34:54 = **280 s**
de pared (~4 min 40 s).

| Job | Duración | Notas |
|---|---:|---|
| `offline_contracts` | 62 s | contratos BCI 7 s; `go install actionlint` 12 s |
| `intelligence_runtime` | 80 s | |
| `backup_restore` | 109 s | |
| `browser_catalog` | 126 s | |
| `store_runtime` | 127 s | |
| `browser_admin` | 131 s | |
| `browser_product_account` | 149 s | setup ~79 s, pruebas ~47 s |
| `browser_commerce` | **174 s** | ruta crítica |
| `checks` (gate) | 13 s | espera a todos los lanes |

Las seis validaciones corren en paralelo. El tiempo de pared lo domina
`browser_commerce`; optimizar un lane que no sea la ruta crítica no reduce el
tiempo total.

### Desglose de la ruta crítica (`browser_commerce`)

| Paso | Duración |
|---|---:|
| `Prepare isolated store` (pulls + `docker compose up`) | 22 s |
| `Install isolated browser QA tools` | 48 s |
| — npm cache | hit |
| — Playwright browser cache restore | 14.5 s |
| — APT download cache restore | hit |
| — instalación/verificación de Chromium y dependencias | 26 s |
| Pruebas: carrito | 22 s |
| Pruebas: checkout colombiano | 23 s |
| Pruebas: funnel de venta con pago simulado | **41 s** |
| Evidencia + cleanup | 8 s |

### Observaciones

- Las cachés de npm, Playwright y APT ya están en hit. El costo restante de
  setup es instalar dependencias del sistema en un runner efímero (26 s) y
  restaurar el navegador (14.5 s).
- `Prepare isolated store` repite pulls de imágenes en cada lane. Compartir un
  store pre-horneado o una imagen de WordPress/WooCommerce ya instalada es la
  mayor oportunidad estructural, pero requiere un cambio de topología/artefactos.
- Rebalancear pruebas entre lanes (por ejemplo mover el funnel de 41 s) puede
  ganar ~7 s de pared como máximo, pero cambia la semántica de los lanes y exige
  revisar manifiesto, serial-control y contrato de topología.
- Dividir `browser_commerce` en dos jobs ahorraría ~41 s de pared, pero añade un
  lane noveno: requiere una topología V3 y no debe hacerse unilateralmente.
- El gate `checks` solo consume 13 s; no es el cuello de botella.

## Dropify catalog validation

Corrida base: **48377990799** (success), 18:46:59 → 18:50:51 = **232 s**
(~3 min 52 s). El job de preparación produce artefactos que consume la matriz.

| Job | Duración |
|---|---:|
| `catalog-prepare` | 26 s |
| `catalog-receipts` | 17 s |
| `catalog-wordpress (live-reader)` | **179 s** (ruta crítica) |
| `catalog-research (windows)` | 144 s |
| `catalog-research (normal)` | 136 s |
| `catalog-research (missing)` | 127 s |
| `catalog-research (crash)` | 92 s |
| `catalog-wordpress (commercial)` | 72 s |
| `catalog-wordpress (normal-offset)` | 69 s |
| `catalog-wordpress (commercial-draft)` | 51 s |

En los jobs de WordPress, el paso dominante es "Install and activate ... with
synthetic WooCommerce draft CRUD" (~59 s), seguido del boot del candidato live.
La matriz ya reutiliza artefactos del job de preparación; el costo restante es
trabajo real de instalación/activación en WordPress.

## Actionlint binary cache (measured)

`offline_contracts` restores the pinned actionlint binary instead of running
`go install` every time (cache saved from protected main only).

| Run | Restore | go install + validate | Save | `offline_contracts` job |
|---|---:|---:|---:|---:|
| 48421902388 (cache miss, first main run) | 0 s | 11 s | 2 s | 69 s |
| 48422280924 (cache hit, next main run) | 3 s | 0 s | skipped | 59 s |

Net: **-10 s (-14.5 %)** in `offline_contracts`, with the same actionlint version
and the same negative control. Wall clock is unchanged because this lane is not
the critical path.

## Playwright browser cache

All required CI browser suites launch headless browsers. The cached Playwright
installation therefore stores only the Chromium headless shell plus ffmpeg
instead of the full Chromium download. The cache key carries a `-shell` marker,
so an older full-browser cache is never mistaken for the new layout.

Local size evidence on this workstation:

| Installed browsers | Size |
|---|---:|
| full Chromium + headless shell + ffmpeg | 742.7 MiB |
| headless shell + ffmpeg (CI layout) | ~290.5 MiB |

Measured on the first cache hit after the shell-only cache was saved
(main run 48426359215, `browser_commerce`):

| Step | Before (full cache) | After (shell cache) | Delta |
|---|---:|---:|---:|
| Restore Playwright browser cache | 14.5 s | **8.0 s** | **-6.5 s (-45 %)** |
| Install/verify Chromium runtime | 26 s | 22.1 s | -3.9 s |
| Whole "Install isolated browser QA tools" | 48 s | **34 s** | **-14 s (-29 %)** |

No browser engine or headless suite was removed. Headed manual QA still
installs full Chromium locally, outside CI.

## Post-optimization Full CI shape

Main run 48426359215 (success, cache hits for actionlint and Playwright), per-job
durations from `bci.py ci-audit`:

| Job | Seconds |
|---|---:|
| browser_commerce | 168 |
| browser_product_account | 148 |
| browser_admin | 141 |
| browser_catalog | 139 |
| backup_restore | 121 |
| store_runtime | 118 |
| intelligence_runtime | 67 |
| offline_contracts | 44 |
| checks | 9 |

Job durations are the comparable metric; wall time across runs also includes
queue/dispatch overhead (187 s in this run versus 286 s in the earlier audit
run), which is not attributable to the caches. The critical path is still
`browser_commerce`, but its margin over `browser_product_account` is only
**20 s**. Further browser-setup optimization is therefore capped at about 20 s
of wall clock before another lane becomes critical; beyond that requires
sharing the prepared store across jobs (topology/artifact change).

The same comparison also bounds the Playwright claim honestly: the setup step
dropped 14 s, while the `browser_commerce` job only dropped 6 s (174 s → 168 s)
because browser test time varies by about that much. Only the setup-step delta
is attributed to the cache.

## Recomendaciones priorizadas

| Prioridad | Acción | Estado / ganancia | Riesgo |
|---|---|---|---|
| P0 | Usar el Developer Toolkit local (`quick --domain auto`, `preflight`) | aplicado; menos corridas remotas y diagnóstico más rápido | Bajo |
| P1 | Auditoría de tiempos reproducible (`dev_bench`, `ci-audit`) | aplicado | Bajo |
| P2 | Cachear el binario de actionlint | **aplicado: -10 s** en `offline_contracts` | Medio; no cambia wall clock |
| P2 | Cachear solo el headless shell de Playwright | **aplicado: setup -14 s (-29 %)**, headroom de pared ≤20 s | Medio |
| P2 | Rebalancear pruebas entre lanes | no aplicado; ganancia ≤20 s | Medio-alto; exige manifiesto/topología |
| P3 | Compartir el store preparado o dividir `browser_commerce` | no aplicado | Alto; topología V3/artefactos compartidos |

Conclusión: se aplicaron y midieron dos optimizaciones de caché sin reducir
cobertura. La ruta crítica restante es trabajo real de integración; los cambios
estructurales que quedan deben coordinarse con los otros agentes y con revisión
del contrato de topología.

## Condiciones de comparación

- Mismo runner class y sistema operativo para todas las cifras.
- Solo corridas exitosas; una corrida cancelada o fallida no es comparable.
- Las duraciones incluyen el setup del job, no la espera de cola.
- Las mediciones locales del Developer Toolkit están en
  `docs/developer-toolkit.md` y usan la misma máquina para antes/después.

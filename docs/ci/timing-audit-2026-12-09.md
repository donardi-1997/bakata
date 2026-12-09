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

## Recomendaciones priorizadas

| Prioridad | Acción | Ganancia estimada | Riesgo |
|---|---|---|---|
| P0 | Usar el Developer Toolkit local (`quick --domain auto`, `preflight`) para iterar antes de despachar CI | Reduce corridas remotas y tiempo de diagnóstico | Bajo; no cambia CI |
| P1 | Documentar/automatizar la auditoría de tiempos (`dev_bench` + esta tabla) | Detecta regresiones de duración | Bajo |
| P2 | Cachear el binario de actionlint por versión | ~10 s en `offline_contracts` | Medio; no mejora el tiempo de pared |
| P2 | Rebalancear pruebas entre lanes de navegador | ~7 s de pared | Medio-alto; exige revisión de manifiesto/topología |
| P3 | Dividir `browser_commerce` o pre-hornear el store | ~41 s o más | Alto; topología V3/artefactos compartidos |

Conclusión: las mejoras seguras de esta iteración están en el plano local
(preflight, dominios, inventario y benchmark). Las ganancias restantes de CI
requieren cambios transversales que deben coordinarse con los otros agentes y
con revisión del contrato de topología; no se aplicaron en esta auditoría.

## Condiciones de comparación

- Mismo runner class y sistema operativo para todas las cifras.
- Solo corridas exitosas; una corrida cancelada o fallida no es comparable.
- Las duraciones incluyen el setup del job, no la espera de cola.
- Las mediciones locales del Developer Toolkit están en
  `docs/developer-toolkit.md` y usan la misma máquina para antes/después.

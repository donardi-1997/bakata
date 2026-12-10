# Topología V3 de Full CI — brief de decisión

Fecha: 2026-12-09. Estado: **propuesta, requiere decisión de los propietarios
del contrato de topología**. No se modificó `ci.yml` ni ningún contrato.

## Decisión 2026-12-09

Se mantiene **V2 (opción A)** hasta cerrar la activación técnica de Control. La
opción C se reevaluará después mediante una migración coordinada y benchmarks
reproducibles. No se modifica el inventario obligatorio de jobs.

## Datos medidos

Corrida `main` 48426359215 (success, cachés actionlint y Playwright en hit),
duraciones por job:

| Job | Segundos |
|---|---:|
| browser_commerce | 168 |
| browser_product_account | 148 |
| browser_admin | 141 |
| browser_catalog | 139 |
| backup_restore | 121 |
| store_runtime | 118 |
| intelligence_runtime | 67 |
| offline_contracts | 44 |
| checks (gate) | 9 |

Ruta crítica actual: `browser_commerce` (168 s), con solo **20 s** de margen
sobre `browser_product_account`. El wall clock de los checks es ~177 s.

Desglose usado para proyectar (pasos medidos en corridas anteriores):

- setup por job de navegador ≈ 66 s: store 22 s + herramientas/navegador 34 s +
  bootstrap/fixtures/cleanup ≈ 10 s;
- pruebas de `browser_commerce`: carrito 22 s + checkout 23 s + funnel/verificación 41 s;
- pruebas de `browser_product_account`: shop 12 s + producto 14 s + cuenta 21 s.

## Opciones

| Opción | Cambio | Wall proyectado | Minutos de runner | Riesgo |
|---|---|---:|---:|---|
| A | Mantener V2 | ~177 s | base (~946 s de jobs) | nulo |
| B | Dividir `browser_commerce` en `browser_commerce` (carrito+checkout) y `browser_funnel` (funnel+verify) | ~157 s (**−20 s, −12 %**) | +50 s (+5 %) | medio |
| C | B + dividir `browser_product_account` (shop/producto vs cuenta) | ~130 s (**−47 s, −27 %**) | +81 s (+9 %) | alto |

Proyección B: commerce 111 s, funnel 107 s; el nuevo crítico pasa a ser
product_account 148 s.

Proyección C: shop/producto 92 s, cuenta 87 s; el crítico pasa a ser
`backup_restore` 121 s.

Supuestos: las pruebas se mueven sin cambiar su contenido ni sus fixtures; cada
job nuevo paga su propio setup; los runners siguen siendo `ubuntu-24.04` de
GitHub-hosted. Las cifras son una cota razonable, no una promesa: se medirán con
`bci.py ci-audit <run nuevo> --compare 48426359215` tras implementar.

## Contratos que habría que cambiar

Cualquier V3 toca contratos compartidos y requiere coordinación:

- `scripts/bci_topology.py`: marcador V3 y tupla de lanes (V1/V2 deben seguir
  aceptándose como históricas).
- `docs/ci/required-step-manifest.json`: `ci_topology` y digest del workflow.
- `docs/ci/foundation-topology-contract.md`: versión y propietarios.
- `scripts/bci_parallel.py`: `VALIDATION_JOBS`, `SERIAL_JOBS`, artefactos
  seriales y sus tests de paridad.
- `scripts/bci_gate.py`: `EXPECTED` y `SERIAL_EXPECTED`.
- `.github/workflows/ci.yml`: jobs nuevos, copias seriales y `needs` del gate.
- Coordinación con los propietarios de Control, release y los agentes 1/2/3.

## Recomendación

- Si prioriza **tiempo de pared**: opción C, con la medición posterior y la
  revisión de manifiesto/topología en un PR separado.
- Si prioriza **costo de runners**: mantener A; las ganancias de caché ya
  entregadas redujeron el setup sin añadir jobs.
- B es el punto medio si se quiere validar el proceso V3 con un solo lane nuevo.

No se implementará ninguna opción hasta que los propietarios del contrato de
topología lo decidan; hacerlo unilateralmente rompería a los otros agentes.

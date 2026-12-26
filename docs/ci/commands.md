# CI: comandos

Desde la raíz del repositorio (PowerShell: `python`; Linux/macOS: `python3`). El flujo de un cambio está en la skill `bakata-change`.

**Regla para integrar (decisión de la dueña, 2026-12-25):** Full CI verde del SHA exacto. Vale el `ci.yml` que el PR corre solo; no hace falta además una corrida manual con `full`, porque son los mismos ocho lanes y `checks`. Si existe una corrida manual de ese SHA, también tiene que estar verde. Después de integrar, `main` lo corre otra vez.

| Comando | Uso |
|---|---|
| `python scripts/bci.py fast` | Iteración local: contratos BCI, seguridad, lockfiles, diseño y configuración Compose. No requiere levantar servicios. |
| `python scripts/bci.py affected` | Clasifica cambios y sus suites conocidas; es asesoría, no aprobación ni sustituto de Full CI. Si hay rutas compartidas, ambiguas o sin clasificar, despacha Full CI. |
| `python scripts/bci.py affected --plan-only` | Imprime el plan conservador sin despachar. |
| `python scripts/bci.py full` | Despacha y espera el workflow autoritativo `ci.yml`; requiere `gh auth login`. Full CI verde es obligatorio antes de integrar o desplegar. Un PR contra `main` ya lo corre solo: son los mismos ocho lanes y `checks`. |
| `python scripts/bci.py rerun <ejecución> [--apply]` | Clasifica una falla de CI. Solo si fue externa, con `--apply` repite una vez los trabajos fallidos. |
| `python scripts/bci.py control` | Medición manual: corre Full CI y luego repite en serie los ocho lanes; no sustituye el gate. |
| `python scripts/bci.py nightly` | Despacha validaciones extendidas y diagnóstico Lighthouse contra `main`. |
| `python scripts/bci.py preflight` | Preflight local: diagnóstico de entorno, caché y cupos antes de una suite pesada. |
| `python scripts/bci.py quick [--domain auto]` | `fast` + tests del toolkit dentro de un cupo compartido; `auto` añade dominios según los archivos modificados. |
| `python scripts/bci.py domain <scripts\|php\|compose\|security\|docs\|qa>` | Suite local por dominio; `--strict` hace bloqueante el análisis estático advisory (zizmor). |
| `python scripts/bci.py evidence` / `bench` | Evidencia JSON del entorno o mediciones reproducibles de rendimiento. |
| `python scripts/bci.py sandbox …` / `slots …` | Sandboxes aislados Control/Intelligence/PROD local y cupos de concurrencia. |
| `python scripts/bci.py inventory [--json]` | Inventario read-only de worktrees, ramas, sandboxes, locks y espacio recuperable; limpieza en dry-run. |
| `python scripts/bci.py e2e run <escenario> --sandbox control` | E2E local reutilizable con fixtures, URL aislada y evidencia JSON. |

OpenCode y Codex que trabajen en este checkout, y BBA cuando opere con un
checkout de desarrollo, deben ejecutar `fast` durante iteraciones; pueden usar
`affected` para orientar la revisión, pero nunca reportar una aprobación ni
integrar/desplegar sin Full CI exitoso para el SHA exacto, sea el del PR o el de `full`. El runtime Lambda de
BBA no tiene checkout ni shell: sus releases requieren que el operador aporte
la evidencia Full CI del SHA revisado, además de su suite y paquete propios.
No reintentar suites fallidas indiscriminadamente; conservar logs/evidencia y
diagnosticar primero. `nightly` es diagnóstico extendido, no reemplaza el gate
de Full CI. `control` es un modo de medición explícito que necesita minutos
adicionales: primero exige Full CI paralelo y su `checks` exitoso, y después
ejecuta la misma cobertura serial en el SHA fijado.

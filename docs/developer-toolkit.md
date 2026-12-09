# Bakatá Developer Toolkit

Herramientas locales para agentes OpenCode/Codex y desarrolladores: diagnóstico
del entorno, cachés compartidas, límites de concurrencia y sandboxes aislados.
**No sustituye Full CI**: `python scripts/bci.py full` sigue siendo el gate
oficial antes de integrar o desplegar.

## Inicio rápido

PowerShell 7 (Windows):

```powershell
. .\scripts\dev_env.ps1                    # refresca PATH y exporta cachés
python scripts\dev_doctor.py               # diagnóstico reproducible
python scripts\dev_slot.py status          # cupos de pruebas pesadas
python scripts\dev_sandbox.py list         # sandboxes de este worktree
```

WSL / Linux / macOS:

```sh
source scripts/dev_env.sh
python3 scripts/dev_doctor.py
python3 scripts/dev_slot.py status
python3 scripts/dev_sandbox.py list
```

## Herramientas

El diagnóstico comprueba versiones mínimas y distingue herramientas requeridas
de recomendadas. En este equipo están disponibles:

| Herramienta | Uso en Bakatá | Estado |
|---|---|---|
| git, gh | historia, PRs, `bci.py full` | requerido / recomendado |
| docker + Compose v2 | sandboxes, validación de Compose | requerido |
| Python 3.10+ | scripts BCI y toolkit | requerido |
| PHP 8.3 | lint PHP, WP-CLI | requerido |
| Node + Playwright CLI | QA de navegador (`qa/`) | requerido para QA |
| uv, Ruff | entornos y lint Python | recomendado |
| ripgrep, fd, jq | búsqueda y evidencia JSON | recomendado |
| Trivy, zizmor, actionlint | escaneo y auditoría de workflows | recomendado |
| Composer, WP-CLI | dependencias PHP y WordPress | recomendado |
| WSL2 Ubuntu 24.04 | paridad POSIX en Windows | recomendado |
| Mailpit (Docker) | captura de correo local | por sandbox |
| Moto, DuckDB | mocks AWS y análisis de evidencia | opcional (`uv`) |

Instalaciones locales usadas en este equipo (Windows):

```powershell
winget install --id sharkdp.fd -e
winget install --id jqlang.jq -e
winget install --id rhysd.actionlint -e
winget install --id AquaSecurity.Trivy -e
php scripts/dev_bootstrap_tools.py --install composer   # Composer verificado por SHA-256
php scripts/dev_bootstrap_tools.py --install wp-cli     # WP-CLI verificado por SHA-512
uv venv .cache/bakata/pyenv
uv pip install --python .cache/bakata/pyenv/Scripts/python.exe "moto[server]" duckdb boto3
```

## Dev Doctor

`scripts/dev_doctor.py` inspecciona sin arrancar contenedores ni cambiar
configuración global:

- sistema, CPU, RAM disponible, disco libre y cupos de prueba;
- checkout git (rama/SHA/remoto), estado y finales de línea CRLF;
- versiones de herramientas con mínimos (`python>=3.10`, `node>=20`, `php>=8.1`, `docker>=24`);
- autenticación `gh`, daemon Docker y Compose;
- distribución WSL (solo Windows);
- puertos del store por defecto y de cada sandbox inicializado;
- frescura del PATH de la sesión frente al PATH de usuario/máquina;
- imágenes Docker sin versión/digest en los Compose;
- tamaño de cachés y dependencias de Playwright.

```powershell
python scripts\dev_doctor.py                 # tabla legible
python scripts\dev_doctor.py --json          # JSON para agentes/evidencia
python scripts\dev_doctor.py --strict        # warnings también fallan
python scripts\dev_doctor.py --report .cache\bakata\doctor.json
```

Códigos de salida: `0` correcto, `1` fallo requerido, `2` warning con `--strict`.

### PATH

Detecta dos problemas distintos:

1. **Sesión desactualizada**: el PATH de usuario ya contiene directorios de
   herramientas instaladas después de abrir la terminal. Solución:
   `. .\scripts\dev_env.ps1` (PowerShell) o `source scripts/dev_env.sh`.
2. **PATH de usuario incompleto**: `--fix-path` agrega únicamente directorios
   existentes (`WinGet\Links`, `~/.local/bin`, `tools/bin`) y guarda un respaldo
   JSON del valor anterior en `.cache/bakata/path-backup-*.json`.

```powershell
python scripts\dev_doctor.py --fix-path
```

### Finales de línea

`.gitattributes` fija `* text=auto eol=lf` para texto y marca binarios. Esto
evita que un checkout Windows con `core.autocrlf=true` entregue CRLF a scripts
y contratos de digest calculados sobre los bytes del repositorio.

```powershell
python scripts\dev_doctor.py --fix-eol
```

`--fix-eol` solo reescribe copias de trabajo cuyo índice git ya es LF; no toca el
índice, no ejecuta una renormalización masiva y no modifica `core.autocrlf`.

## Dev Slot

Los agentes comparten una máquina de 16 GB. `scripts/dev_slot.py` implementa
cupos por proceso con archivos bloqueados atómicamente en un directorio común a
todos los worktrees del usuario:

| Plataforma | Directorio por defecto | Override |
|---|---|---|
| Windows | `%LOCALAPPDATA%\Bakata\slots` | `BAKATA_LOCK_DIR` |
| WSL/Linux | `$XDG_RUNTIME_DIR/bakata-slots` o `~/.cache/bakata-slots` | `BAKATA_LOCK_DIR` |

Cupos por defecto: 4 con 48 GB+, 3 con 24 GB+, 2 con 14 GB+ y 1 por debajo,
limitado además por CPUs/4. En este equipo (16 GB, 28 hilos) son **2**.

```powershell
python scripts\dev_slot.py status
python scripts\dev_slot.py run --timeout 900 -- python scripts\bci.py fast
python scripts\dev_slot.py prune
$env:BAKATA_TEST_SLOTS = "1"    # opcional: reservar más RAM para otro proceso
```

Liberación automática:

- el proceso que ejecuta `run` mantiene un heartbeat mientras trabaja;
- SIGINT, SIGTERM y SIGBREAK terminan el hijo si sigue vivo y liberan el cupo;
- si el proceso muere abruptamente (`kill -9`, Task Manager), el siguiente
  solicitante detecta el PID inexistente y recupera el cupo de inmediato;
- una sesión abandonada sin PID válido se recupera al vencer `BAKATA_SLOT_TTL`
  (7200 s por defecto);
- `prune` elimina leases obsoletos manualmente.

## Compose Sandbox

`scripts/dev_sandbox.py` crea entornos locales aislados para **Control**,
**Intelligence** y **PROD** (ensayo local; nunca producción real).

Aislamiento efectivo:

- **Por worktree**: el nombre de proyecto incluye un hash estable del checkout.
  Este worktree es `a40d48`; otro checkout es `33f105`, por lo que ambos pueden
  ejecutar `control` a la vez sin compartir contenedores, red ni volúmenes.
- **Por sandbox**: `bakata-sbx-<instancia>-<entorno>` con red, volúmenes,
  base de datos, credenciales generadas y perfil de navegador independientes.
- **Puertos**: bloque asignado por hash y verificado libre al inicializar
  (WP, Mailpit HTTP y SMTP). Se guardan en `.sandbox/<entorno>/.env`.
- **Recursos**: la capa `compose.sandbox.yaml` limita WordPress a 768 MB,
  MariaDB a 512 MB, CLI a 256 MB y Mailpit a 128 MB.
- **Imágenes**: WordPress y MariaDB están fijadas por digest; Mailpit también.

Flujo típico:

```powershell
python scripts\dev_sandbox.py init control
python scripts\dev_sandbox.py up control --mail
python scripts\dev_sandbox.py bootstrap control
python scripts\dev_sandbox.py status control
python scripts\dev_sandbox.py env control --shell powershell | Invoke-Expression
python scripts\dev_sandbox.py logs control --tail 50
python scripts\dev_sandbox.py down control            # conserva datos
python scripts\dev_sandbox.py down control --volumes  # destruye solo este sandbox
```

`up` espera healthchecks (`--wait`), `bootstrap` instala WordPress, WooCommerce,
Bakatá Core y el tema con versiones fijadas. `reset` recrea volúmenes y puede
volver a provisionar con `--bootstrap`.

Comprobación de aislamiento:

```powershell
docker compose ls --format json
docker ps --filter "label=com.docker.compose.project=bakata-sbx-a40d48-control"
docker volume ls --filter "label=com.docker.compose.project=bakata-sbx-a40d48-control"
```

Reglas: no detener proyectos ajenos, no reiniciar Docker/WSL, no usar el
sandbox `prod` para datos comerciales y no reutilizar sus credenciales fuera de
localhost.

## Cachés centralizadas

`scripts/dev_cache.py` concentra descargas en `.cache/bakata` (override:
`BAKATA_CACHE_DIR`): `uv`, `pip`, `npm`, `composer`, navegadores Playwright, XDG
y temporales. Las imágenes Docker ya las comparte el daemon; no se duplican.

```powershell
python scripts\dev_cache.py --stats
python scripts\dev_cache.py --shell powershell
python scripts\dev_cache.py --prune-days 30 --yes
```

## Mediciones

Equipo: Windows, Xeon E5-2680 v4, 16 GB RAM, Docker Desktop. Fecha 2026-12-09.

| Operación | Antes | Después | Nota |
|---|---|---|---|
| `dev_doctor` completo | n/a | **4.34 s** | 25 ok, 5 warn, 4 info |
| Unit tests del toolkit | n/a | **2.21 s** (65 tests) | solo stdlib |
| Sandbox `control` arriba, imágenes frías | n/a | **30.85 s** | incluye pull de Mailpit |
| Sandbox `control` arriba, imágenes calientes | n/a | **22.71 s** | healthchecks incluidos |
| Bootstrap WordPress + WooCommerce | n/a | **57.37 s** (primera), **55.93 s** (segunda) | descarga de WooCommerce |
| Memoria sandbox (3 servicios) | n/a | **151.7 MiB** | límites suman 1408 MiB |
| `test_bci_topology` | error por CRLF | **0.014 s** (5 tests) | tras normalizar copia de trabajo |
| `python scripts/bci.py fast` | **6.86 s, falla** en Windows | pendiente de la siguiente iteración | tests POSIX-only y PATH |

La evidencia cruda de cada corrida se escribe con `--json`/`--report` bajo
`.cache/bakata` o `qa/reports/dev-toolkit` (ignorados por git).

## Uso desde OpenCode

Skills disponibles en `.opencode/skills/`:

- `bakata-dev-toolkit`: diagnóstico, cachés y cupos.
- `bakata-sandbox`: sandboxes Control/Intelligence/PROD.

Ejemplos de instrucciones para un agente:

```text
Antes de empezar: ejecuta `python scripts/dev_doctor.py --json` y corrige
solo los fallos requeridos. Después corre las pruebas pesadas dentro de
`python scripts/dev_slot.py run --timeout 900 -- ...`.
```

```text
Levanta un sandbox desechable de Control, provisiona WordPress y ejecuta la
suite de navegador contra `BAKATA_QA_BASE_URL`. Al terminar, elimina solo el
proyecto `bakata-sbx-<instancia>-control` con `dev_sandbox.py down control --volumes`.
```

Coordinación con agentes 1, 2 y 3: cada worktree tiene su hash de instancia y
sus propios `.sandbox`; los cupos pesados sí son comunes. Antes de iniciar un
sandbox, consulta `docker compose ls` y `python scripts/dev_slot.py status`; no
detengas contenedores de otro proyecto.

## Limitaciones

- Full CI remoto sigue siendo la validación oficial.
- Moto simula AWS: no demuestra permisos, red ni durabilidad reales.
- Mailpit captura correo local; no lo entrega.
- Los sandboxes usan credenciales sintéticas y datos desechables.
- El sandbox `prod` reproduce el entorno localmente; no es producción.

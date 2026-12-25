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

## Comandos BCI locales

`scripts/bci.py` conserva los comandos existentes (`fast`, `affected`, `full`,
`control`, `nightly`, `resume`) y añade aceleradores locales:

| Comando | Uso |
|---|---|
| `python scripts/bci.py doctor --json` | diagnóstico del entorno |
| `python scripts/bci.py preflight` | doctor + caché + cupos antes de una suite pesada |
| `python scripts/bci.py quick` | `fast` + tests del toolkit dentro de un cupo |
| `python scripts/bci.py quick --domain auto` | además ejecuta los dominios implicados por los archivos modificados |
| `python scripts/bci.py domain scripts\|php\|compose\|security\|docs\|qa\|all` | suite local por dominio (`--strict` para zizmor) |
| `python scripts/bci.py evidence --label <nombre>` | evidencia JSON de entorno, git, caché y cupos |
| `python scripts/bci.py bench --repeat 2` | medición reproducible de operaciones locales |
| `python scripts/bci.py sandbox …` / `slots …` | atajos a Dev Sandbox / Dev Slot |
| `python scripts/bci.py inventory [--json]` | inventario read-only de worktrees, ramas, sandboxes, locks y espacio recuperable |
| `python scripts/bci.py ci-audit <run> [--compare <run>]` | duraciones por job, ruta crítica y delta entre corridas de GitHub Actions |
| `python scripts/bci.py ci-status [--refresh]` | snapshot cacheado 60 s de las últimas corridas (menos consultas `gh`) |
| `python scripts/bci.py topology-project --run <run>` | proyección reproducible de V2/B/C desde los datos medidos de ci-audit |
| `python scripts/bci.py e2e run catalog --sandbox control` | escenario E2E local aislado (también `commerce`, `account`, `analytics`, `recovery`, `intelligence`, `customer-service`) |
| `python scripts/bci.py adoption --path Bakata-WA` | auditoría read-only de adopción del toolkit por worktree |
| `python scripts/bci.py bab <comando>` | Bakatá Agent Bus: `init`, `send`, `inbox`, `wait`, `ack`, `status`, `board`, `broadcast` |

`bci_local_tests.py` ejecuta los tests BCI por módulo: en Windows marca como
`SKIP` únicamente los contratos que requieren `fcntl`, `O_NOFOLLOW` o privilegio
de symlink, con el motivo explícito. Cualquier otro fallo sigue siendo `FAIL`.
En POSIX no hay skips por plataforma.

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

### core.worktree y rutas /mnt

Un `core.worktree` apuntando a `/mnt/c/...` deja el checkout ilegible para git de
Windows. Sucede cuando git de WSL escribe configuración compartida. Prevención:

- no ejecutar `git config core.worktree ...` desde WSL sobre un repositorio en
  `/mnt`;
- usar `git -C <ruta>` sin fijar `core.worktree`;
- los tests del toolkit eliminan `GIT_DIR`/`GIT_WORK_TREE` heredados
  (`dev_common.sanitized_env`), para que un test no escriba en el repositorio
  del agente;
- `dev_doctor` comprueba `git config --show-origin --get core.worktree` y falla
  si ve una ruta POSIX en Windows. La corrección se hace en el scope que lo
  definió; si es configuración compartida, se coordina antes de editarla.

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

- **Por worktree**: el nombre de proyecto incluye un hash estable de la raíz de
  sandbox efectiva. Este worktree es `55319b`; otro checkout es `c330e3`, y el
  worktree de Customer Service `9d72cd`, por lo que todos pueden ejecutar
  `control` a la vez sin compartir contenedores, red ni volúmenes. Un
  `BAKATA_SANDBOX_DIR` distinto obtiene automáticamente otra identidad.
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

`up` espera healthchecks (evitarlo: `--no-wait`), `bootstrap` instala WordPress, WooCommerce,
Bakatá Core y el tema con versiones fijadas. `reset` recrea volúmenes y puede
volver a provisionar con `--bootstrap`.

Comprobación de aislamiento:

```powershell
docker compose ls --format json
docker ps --filter "label=com.docker.compose.project=bakata-sbx-55319b-control"
docker volume ls --filter "label=com.docker.compose.project=bakata-sbx-55319b-control"
```

Reglas: no detener proyectos ajenos, no reiniciar Docker/WSL, no usar el
sandbox `prod` para datos comerciales y no reutilizar sus credenciales fuera de
localhost.

## E2E local por escenario

`scripts/dev_e2e.py` reutiliza las suites de navegador que ya exige Full CI,
pero contra un sandbox local aislado y con evidencia propia. Todos los runners
resuelven `BAKATA_QA_BASE_URL` (con fallback a `BAKATA_QA_URL` y 8080), así que
una prueba local nunca golpea el store de otro agente por accidente.

```powershell
python scripts\bci.py e2e list
python scripts\bci.py e2e plan commerce --sandbox control
python scripts\bci.py e2e run catalog --sandbox control
python scripts\bci.py e2e run commerce --sandbox control --keep-going
python scripts\bci.py e2e run customer-service
```

| Escenario | Sandbox | Cobertura |
|---|---|---|
| `catalog` | sí | home vacío, catálogo poblado, footer, presentación, performance/SEO |
| `analytics` | sí | consentimiento y providers de analytics |
| `commerce` | sí | carrito, accesibilidad de checkout, funnel con pago simulado y verificación de orden |
| `account` | sí | shop, producto, validación, recarga y aislamiento de cuenta/pedidos |
| `recovery` | sí | migración HPOS, rollback a posts storage y restauración de base de datos |
| `scheduler` | sí | Action Scheduler: encolado, ejecución del callback y cola vacía |
| `release-recovery` | no | identidad de release, install/rollback/recuperación desde `/srv/bakata/current` (WSL) y contrato de arranque del runtime compuesto |
| `runtime-rehearsal` | no | ensayo WP/MariaDB de migración, rollback y recuperación con Docker aislado (WSL) |
| `control-portal` | no | inventario read-only del portal Control con backend simulado |
| `intelligence` | no | adquisición determinista y export visible de Dropify |
| `customer-service` | no | contrato WhatsApp de Customer Service |
| `provider-failures` | no | mutaciones condicionales Dynamo contra Moto (fallos de proveedor) |
| `commercial-contracts` | no | matriz PHP fijada en Docker: inventario, webhooks, pagos/preview, pedidos, logística, posventa y journey de Customer Service |

Cada escenario limpia productos y términos sintéticos antes de correr, aprovisiona
las fuentes locales del tema si faltan, adquiere un cupo de Dev Slot y escribe
`result.json` + logs en `.sandbox/<entorno>/e2e/<run>/` (sandbox) o
`qa/reports/dev-toolkit/e2e/` (offline). `--fresh` recrea únicamente el sandbox
propio antes de provisionar.

`recovery` alterna HPOS con `wp wc hpos enable/disable --with-sync`, muta una
orden sintética y restaura un snapshot con `wp db export/import` dentro del
sandbox desechable. `provider-failures` ejecuta pruebas Moto con el venv
compartido: nunca usa credenciales AWS reales. `release-recovery` valida
identidad, install/rollback/recuperación del ejecutor de releases con directorios
temporales (18/18 tests bajo WSL) y el contrato de arranque del runtime
compuesto; nunca toca `/srv/bakata/current` real ni PROD.

Para los Agentes 1 y 3, `runtime-rehearsal` reproduce el ensayo WP/MariaDB en
WSL con Docker y recursos exclusivos `bakata-a3-wpdb-*`:

```powershell
python scripts\bci.py e2e run runtime-rehearsal
```

La prueba real del adaptador productivo (`scripts/test_runtime_adapter_docker.py`)
requiere, sin debilitar sus controles:

- custodia `uid 0`: `/srv/bakata/current` (symlink), su target y el directorio de
  releases deben pertenecer a root y el padre no ser escribible por grupo/otros
  (`resolve_release` falla con `untrusted-release-custody` si no se cumple);
- Docker disponible para el usuario que ejecuta la prueba;
- ZIP oficial de Mercado Pago 8.11.0
  (`sha256 07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989`) y
  ZIP candidato `mp-admin-outage-canonical.zip`
  (`sha256 789cb8aa1ae8f83c331f965585aee4ce084e7485b02afdc3b6a7ce7fa5deddf0`).

```sh
BAKATA_MP_ZIP=.cache/bakata/fixtures/woocommerce-mercadopago.8.11.0.zip \
BAKATA_MP_CANDIDATE_ZIP=.cache/bakata/fixtures/mp-admin-outage-canonical.zip \
BAKATA_ADAPTER_DOCKER_TEST=1 sudo -E python3 scripts/test_runtime_adapter_docker.py
```

Los ZIP quedan en `.cache/bakata/fixtures/` (ignorado por git). En este equipo WSL
no tiene `sudo` sin contraseña, así que la prueba se detiene correctamente en
`untrusted-release-custody`; debe ejecutarse en un host con esa custodia. No se
debilita la comprobación de custodia para hacerla pasar.

Tiempos medidos en este equipo con sandbox caliente (2026-12-09, todos PASS):

| Escenario | Tiempo |
|---|---:|
| `catalog` | 94.2 s (7/7 pasos) |
| `commerce` | 145.2 s (10/10) |
| `account` | 191.8 s (11/11) |
| `recovery` | 86.0 s (1/1) |
| `scheduler` | 26.6 s (1/1) |
| `release-recovery` | 1.3 s (2/2) |
| `runtime-rehearsal` | 28.9 s (1/1) |
| `analytics` | 14.1 s (2/2) |
| `control-portal` | 5.4 s (1/1) |
| `intelligence` | 3.2 s (2/2) |
| `customer-service` | 0.2 s (1/1) |
| `commercial-contracts` | 9.0 s (12/12) |
| `provider-failures` | 105.6 s (1/1) |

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
| `dev_doctor` completo | 4.34 s | **3.43 s** | mediana de 2; escaneo de caché con `scandir` |
| `bci.py preflight` | **14.70 s** | **3.65 s** | **−75.2 %**: una sola lectura de caché y escaneo eficiente |
| Unit tests del toolkit | 2.21 s (65) | **4.70 s** (87) | más cobertura: bench, dominios, skills |
| `bci_local_tests` BCI | 6.86 s y **falla** (5 errores) | **8.99 s**, 29 pass / 3 skip / 0 fail | los 3 skips son POSIX-only y explícitos |
| `bci.py quick --domain auto` | n/a | **30.44 s** | `fast` + toolkit + 3 dominios bajo un cupo |
| Sandbox `control` arriba, imágenes frías | n/a | **30.85 s** | incluye pull de Mailpit |
| Sandbox `control` arriba, imágenes calientes | n/a | **22.71 s** | healthchecks incluidos |
| Bootstrap WordPress + WooCommerce | n/a | **57.37 s** (primera), **55.93 s** (segunda) | descarga de WooCommerce |
| Memoria sandbox (3 servicios) | n/a | **151.7 MiB** | límites suman 1408 MiB |
| `test_bci_topology` | error por CRLF | **0.014 s** (5 tests) | tras normalizar copia de trabajo |

Las medianas de `dev_bench --repeat 2` se guardan en
`qa/reports/dev-toolkit/bench-*.json` (ignorado por git). La línea base local se
puede conservar con `--baseline` y comparar con `--compare`.

La evidencia cruda de cada corrida se escribe con `--json`/`--report` bajo
`.cache/bakata` o `qa/reports/dev-toolkit` (ignorados por git).

## Adopción por agentes

`scripts/dev_adoption.py` recorre todos los worktrees sin escribir en ellos y
clasifica cada uno como `active`, `available`, `outdated`, `not-installed` o
`missing-worktree`, indicando commits detrás de `main`, skills presentes,
sandboxes inicializados, caché y evidencia.

```powershell
python scripts\bci.py adoption
python scripts\bci.py adoption --path Bakata-WA --path Bakata-DX --path jolly-moon
python scripts\bci.py adoption --json
```

Observado el 2026-12-09:

| Worktree | Rama | Nivel | Detrás de main | Skills | Sandboxes |
|---|---|---|---:|---:|---:|
| `jolly-moon` (este agente) | `feat/dx-platform-07-adoption` | `active` | 1 | 2 | 1 |
| `Bakata-DX` | `feat/local-developer-toolkit` | `not-installed` | 136 | 0 | 0 |
| `Bakata-WA` (Customer Service) | `feat/whatsapp-customer-service` | `outdated` | 20 | 2 | 0 |

Contrato recomendado para cada agente (sin tocar su worktree):

1. `git fetch origin && git merge origin/main` en su propio checkout.
2. `. .\scripts\dev_env.ps1` (o `source scripts/dev_env.sh`).
3. `python scripts\dev_doctor.py` y `python scripts\dev_slot.py status`.
4. Antes de limpiar: `python scripts\dev_inventory.py` (dry-run).
5. Para QA de navegador: `python scripts\bci.py e2e run catalog --sandbox control`
   usando su propia instancia de sandbox.

## Coordinación entre agentes

Cinco agentes comparten esta máquina: agentes 1, 2, 3, Customer Service
(worktree `Bakata-WA`) y el agente de este worktree. No hay estado compartido de
aplicación: la coordinación es por sistema operativo y git.

- **Dev Slot** es común a todos: `%LOCALAPPDATA%\Bakata\slots` en Windows. Cada
  agente etiqueta su lease (`--owner`, o `OPENCODE_SESSION_ID` por defecto);
  `dev_slot.py status` muestra owner/PID y `prune` solo elimina leases obsoletos.
- **Dev Sandbox** es por worktree: `python scripts/dev_sandbox.py instances`
  enumera todos los worktrees con su hash y sandboxes sin escribir nada.
- **Regla**: operar únicamente el proyecto propio
  `bakata-sbx-<instancia>-<entorno>`; nunca detener otro proyecto ni ejecutar
  `docker prune` global.

Instancias observadas en este equipo:

| Worktree | Rama | Instancia |
|---|---|---|
| `jolly-moon` (este agente) | `dev-toolkit/03-bci-integration` | `55319b` |
| `Bakata-DX` | `feat/local-developer-toolkit` | `c330e3` |
| `Bakata-WA` (Customer Service) | `feat/whatsapp-customer-service` | `9d72cd` |

## Inventario, recuperación y espacio

`scripts/dev_inventory.py` es de solo lectura y cubre todo el checkout
compartido (74 worktrees y 106 ramas en este equipo):

```powershell
python scripts\dev_inventory.py
python scripts\dev_inventory.py --json --jobs 8
```

Informa:

- worktrees con rama, SHA, cambios pendientes, flags `locked`/`prunable`,
  instancia de sandbox y sandboxes inicializados;
- ramas locales clasificadas como `merged`, `upstream-gone`, `stale` o `active`;
- proyectos Compose `bakata-sbx-*`, contenedores, volúmenes y huérfanos cuyo
  worktree ya no existe;
- `index.lock`/`HEAD.lock`/`config.lock`/`packed-refs.lock` con antigüedad; se
  reportan, nunca se borran;
- leases obsoletos de Dev Slot;
- espacio Docker recuperable (`docker system df`) y tamaño de la caché Bakatá.

En esta máquina: 74 worktrees (16 con cambios pendientes), 106 ramas
(59 merged, 36 con upstream eliminado), 0 locks obsoletos y ~11.4 GB
recuperables entre imágenes, build cache y volúmenes.

Limpieza segura (dry-run por defecto, solo caché):

```powershell
python scripts\dev_inventory.py --clean-cache --days 30
python scripts\dev_inventory.py --clean-cache --days 30 --apply --yes
```

Limpieza Docker acotada a un proyecto de sandbox nombrado explícitamente:

```powershell
python scripts\dev_inventory.py --docker-apply bakata-sbx-<instancia>-control
python scripts\dev_inventory.py --docker-apply bakata-sbx-<instancia>-control --yes
```

Sin `--yes` solo imprime el comando. Se rechaza un proyecto desconocido, con
contenedores en ejecución o perteneciente a un worktree existente (salvo
`--allow-owned`). La ejecución es exactamente
`docker compose -p <proyecto> down --volumes`: nunca `docker prune`, ni borrado
de imágenes o build cache compartidas.

Nunca elimina ramas, worktrees, volúmenes ni archivos históricos por sí solo.

## Uso desde OpenCode

Skills disponibles en `.opencode/skills/`:

- `bakata-dev-toolkit`: diagnóstico, cachés y cupos.
- `bakata-sandbox`: sandboxes Control/Intelligence/PROD.
- `bakata-prod-deploy`: despliegue y vuelta atrás de producción, con aprobación de la dueña.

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

# Control Bakatá — runbook operativo central

Estado: índice operativo vivo. No duplica los documentos autoritativos; los
ordena y enlaza. Cualquier procedimiento de ejecución requiere las
autorizaciones descritas en la sección «Gates».

## 1. Fuentes autoritativas

| Tema | Documento |
| --- | --- |
| Arquitectura y módulos del portal | `docs/bakata-control-portal.md` |
| Release preparation / BCO | `docs/bakata-control-release-pipeline.md` |
| Registro de destinos | `docs/bakata-release-target-registry.md` |
| Activación del runtime y rollback | `docs/control-runtime-activation-contract.md` |
| Producción: hechos, respaldo y recuperación | `docs/production.md`, `infra/prod4gb/README.md` |
| Despliegue y vuelta atrás PROD | `docs/ssh-deploy-procedure.md` (no hay QA alojado) |
| Insumos reproducibles del adaptador | `docs/runtime-adapter-inputs-2026-12-09.md` |
| Dossier de ventana | `docs/control-runtime-activation-window-2026-12-09.md` |
| Contrato BCS de proyección | `docs/bcs-control-contract.md` |
| Developer Toolkit | `docs/developer-toolkit.md` |
| Coordinación por hitos | `docs/agent-bus.md` («Protocolo liviano por hitos») |

## 2. Clasificación de acciones

1. **Lectura** (sin autorización adicional): inventario Lightsail/SSM, estado
   del portal, evidencia S3, `gh` de solo lectura, simulaciones IAM
   (`simulate-*`), pruebas en sandbox y suites offline.
2. **Preparación** (sin aplicar): ramas, PRs, change sets de CloudFormation
   (crear/describir/eliminar sin ejecutar), documentos de política, dry-runs,
   manifiestos y dossiers. Nunca modifica PROD/TEST.
3. **Ejecución** (requiere gate): `execute-change-set`, SSM `send-command`
   sobre PROD, escritura S3 de producción, instalación de paquetes en el host,
   habilitar timers o `deploy_enabled`, intervención de ventana.

## 3. Gates de ejecución

| Gate | Estado por defecto | Autorización |
| --- | --- | --- |
| `deploy_enabled` | `false` | Aprobación específica del operador |
| Activación del runtime (`/etc/bakata/runtime-consumes-current`) | ausente | Contrato validado A1/A3 + ventana |
| Despliegues desde Control (los reales van por SSH: `docs/ssh-deploy-procedure.md`) | bloqueados por defecto | Job `dispatch-production` de `.github/workflows/ops-deploy.yml`: environment `production` + rol OIDC `BakataReleaseProductionDeploy` + doble opt-in (`dispatch=true` y variable `BCO_DISPATCH_ENABLED=true`); sin ambos opt-ins no hay llamada AWS |
| Trust del colector de host | apunta al nodo retirado | Actualización IAM autorizada del stack `bakata-control-collectors` |
| IAM de respaldos (#461) | en main, sin aplicar | Autorización del operador |
| Intelligence (`activation`) | `false` | A2 |
| TEST | **no aprovisionado** (sin instancia ni nodo SSM) | Recreación solo con autorización expresa |

PROD vigente: `bakata-prod-4gb`, SSM `mi-00a0a0f9c8820db5c`, IP privada
`172.26.7.217`. Ver `docs/bakata-control-postmigration-4gb-2026-12-15.md`.

## 4. Árbol de decisión

```
¿La acción solo lee? ── sí → ejecutar y registrar evidencia
        │ no
¿Solo prepara (rama, PR, change set, dry-run)? ── sí → preparar; NO aplicar
        │ no
¿Existe autorización específica y ventana coordinada? ── no → PARAR y documentar
        │ sí
Ejecutar con lock compartido + marcador + journal
        │
Verificar release realmente ejecutada
        │
¿Falló? → rollback exacto → verificar → journal rolled-back
          ¿Ambigüedad? → reconciliation-required (latch) → no declarar éxito
```

## 5. Procedimientos de recuperación

### 5.1 Rollback de puntero de release
1. Lock compartido `/run/lock/bakata-candidate-ops.lock` y marcador
   `/var/lib/bakata/production/installation-in-progress`.
2. Leer journal `/var/lib/bakata/production/release-journal.json`.
3. `recover()`: si el puntero apunta al objetivo y hay anterior conocido,
   restaurar y verificar. Si es ambiguo, se persiste `reconciliation-required`
   y se detiene toda operación.
4. Nunca liberar el latch sin reconciliación demostrada.

### 5.2 Restauración de respaldo
1. Comprobar respaldo local/manifiesto y copia remota (`remote-receipt.json`).
2. Verificar el drill (`restore-drill-receipt.json`): tablas, archivos, red
   `none`, `production_activated=false`.
3. Restaurar en entorno desechable y validar antes de cualquier otra acción.
4. Si solo se restaura el puntero, el recibo es `partial-recovery`.

### 5.3 GitHub App sin autenticar
1. Leer `auth` y `auth_error` en la respuesta del portal (códigos fijos, sin
   secretos).
2. `secret-read-failed` → revisar permiso IAM del `DataRole` sobre el ARN exacto.
3. `invalid-key`/`unsupported-key` → formato PEM (PKCS#1/PKCS#8) o tamaño.
4. `token-request-http-<n>` → rate limit/permisos de la App (solo lectura).
5. Nunca cargar ni imprimir el PEM; el operador lo rota en Secrets Manager.

### 5.4 Publicación del portal
1. `bakata_control_portal_publish.py --source <sha>` (dry-run).
2. `--publish` solo con el paquete verificado.
3. Change set con `PackageKey`/`PackageVersion`; describirlo antes de ejecutar.
4. `verify_control_portal_publication.py` debe emitir `VERIFIED`.

## 6. Coordinación

- **A1** Intelligence/dictamen, **A2** Control y cola PROD (§10), **A3**
  UX/runtime y post-swap, **A4** datos/motor y persistencia, **A5** Customer
  Service.
- El detalle operativo de corte, freeze, fixes tardíos y carriles está en
  §§7–11; el protocolo de coordinación por hitos, en `docs/agent-bus.md`.
- Operaciones compartidas requieren ventana coordinada; no operar durante otra
  intervención.
- Registrar cada acción de ejecución en el PR correspondiente con SHA,
  comandos, evidencia y rollback.

## 7. Corte por bloque consolidado (generación)

- **Checkpoint de corte, 10 min antes:** cada carril declara sus PRs
  obligatorios y opcionales para la generación; lo no declarado no entra.
- **Freeze elegible solo tras Full CI verde del SHA exacto:** el job
  `checks` de `.github/workflows/ci.yml` en verde para ese SHA. BPR
  (`.github/workflows/bpr-release-artifact.yml`) exige además el SHA completo
  ya fusionado en `main` con Full CI exitoso.
- **`main` estable durante un `bci full` manual:** mientras corre, no se
  integra nada que cambie el SHA bajo validación; cualquier cambio reinicia
  la evidencia sobre el nuevo SHA.

## 8. Fixes tardíos

- Por defecto, un fix tardío (perf, pulido, telemetría o no bloqueante) viaja
  en la **siguiente generación**.
- Sustitución **antes de BPR** solo por: regresión de seguridad, migración o
  rollback; gate rojo; o dependencia demostrada del objetivo del release. El
  SHA sustituto repite el freeze (§7 y §9) y su propio BPR; entre BPR y
  send-intent tampoco se sustituye. Registrar motivo y alcance.
- Tras el **send-intent** el SHA nunca se sustituye: un flake externo conserva
  freeze y run; un fix posterior va en otra generación.
- El GO de evaluación puede revocarse sin afectar el cierre técnico de la
  generación.

## 9. Listo-para-freeze por carril

| Carril | Criterio mínimo |
| --- | --- |
| A1 | Dictamen y dependencias declaradas; alcance de activación explícito |
| A2 | Alcance y SHA definidos; política de migración y rollback; autorización; slot PROD; CI exacto del SHA |
| A3 | Escenarios y huellas definidos; prueba de arranque con las herramientas presentes en la imagen; ventana sin captura si hay evaluación |
| A4 | Regla, contrato y persistencia probados, con SHA mínimo y resultado discriminante definidos antes del corte |
| A5 | Sin criterio de freeze: no bloquea la generación; sus merges ya en `main` viajan por ancestría |

## 10. Cola única PROD de A2

- Un solo release ocupa la cola desde el staging persistente hasta
  cierre + ledger; ningún otro release entra en paralelo (el workflow
  `ops-deploy.yml` serializa por target con su grupo de concurrencia).
- La evaluación se reserva en la **misma** cola, como entrada separada que
  espera su turno: nunca se ejecuta en paralelo con el release ni ocupa o
  desplaza su slot.
- Si el cierre ya existe y falta el ledger, reconciliar antes de liberar el
  slot.
- La reanudación es por observación del estado (host/S3/GitHub), nunca por
  reenvío de la operación.
- Modo reanudable local (opt-in): `bakata_ops_deploy.py --follow-closeout --journal <ruta-privada> --dispatch-receipt <recibo>` sigue un `command_id` conocido, attesta en una sola observación vía `bakata_ops_ssm.observe` y solo entonces llama el cierre existente; nunca despacha.
- El journal del operador es local, atómico y restrictivo, con solo ids operativos (sin frase, `owner_sub`, credenciales ni logs); la reanudación reconstruye por observación SSM/S3 y, ante cero/múltiples coincidencias o conflicto CAS, queda bloqueada sin reenviar.
- Cadena CD local (opt-in): `bakata_ops_deploy.py --chain --source <SHA-40> --journal <ruta>` es dry-run por defecto e imprime el plan; solo con `--execute-chain` persiste `bpr-intent`/`staging-intent` antes de cada efecto y reanuda por observación (BPR existente adoptado sin re-despachar; staging verificado y solo repin si falta).
- Al llegar a `ready-to-dispatch` se detiene e imprime el comando `gh workflow run ops-deploy.yml ...` exacto sin ejecutarlo: el dispatch PROD sigue manual por ese workflow y `--follow-closeout` continúa desde el receipt que pase el operador.

## 11. Matriz paralelo vs. serializado

| Modo | Trabajos |
| --- | --- |
| Paralelo | PRs, CI, sandboxes; BPR de un candidato aceptado fuera del host |
| Serializado | Promoción a staging, repin, envío, swap, observación independiente, cierre y evaluación/captura activa |

Ningún trabajo serializado se solapa con otro: el siguiente empieza solo tras
el cierre (técnico o reconciliado, §10) del anterior.

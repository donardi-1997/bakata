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
| Recuperación PROD/TEST | `docs/prod-recovery-two-environments.md` |
| Promoción y runbook QA/PROD | `docs/qa-production-promotion.md`, `docs/qa-production-release-runbook.md` |
| Insumos reproducibles del adaptador | `docs/runtime-adapter-inputs-2026-12-09.md` |
| Dossier de ventana | `docs/control-runtime-activation-window-2026-12-09.md` |
| Contrato BCS de proyección | `docs/bcs-control-contract.md` |
| Developer Toolkit | `docs/developer-toolkit.md` |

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
| Ejecución de despliegues | bloqueada | Environment `production` en GitHub + rol OIDC `BakataReleaseProductionDeploy` + job AWS/SSM inexistente |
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

- **A2** Intelligence, **A3** runtime y PROD, **A4** QA/toolkit, **A5**
  Customer Service.
- Operaciones compartidas requieren ventana coordinada; no operar durante otra
  intervención.
- Registrar cada acción de ejecución en el PR correspondiente con SHA,
  comandos, evidencia y rollback.

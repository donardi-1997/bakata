# Acta C8-AMD-1 (GA-11): borrador definitivo para una única ratificación

Estado 2026-12-19: **borrador preparado, NO firmado, NO acreditado.** Plantilla: `docs/c8-amendment-single-owner.md` §10 (Anexo B). Nada aquí sustituye evidencia: cada fila cita su fuente; las filas sin evidencia retenida quedan `PENDIENTE` y bloquean el resultado global (cualquier FAIL/INCIERTO = NO ACREDITADO).

Entorno: sandbox `bakata-sbx-c8-sandbox` (`ubuntu@3.89.147.155`). Candidato de código acreditado: `a0dbd1f062fe1d50cbcc96a32360cb3b96db1483`, Full CI run `50532925221`, success, attempt 1 (los commits posteriores solo de documentación no alteran el código sellado). PROD: sin cambios.

## Criterios GA

| Gate | Estado | Evidencia / acción restante |
|---|---|---|
| GA-1, GA-2 | Según C8-AMD-1 ratificada | referencia de la ratificación (no re-explorada) |
| GA-3 regla /32 | **PASS** 2026-12-19 | `aws lightsail get-instance-port-states`: 22/tcp solo `181.55.70.30/32`; releído hoy 19:5xZ idéntico |
| GA-4 huella/custodia | **PASS** 2026-12-19: el propietario ejecutó la comprobación local, obtuvo `SHA256:fKote/apz6R5bUg7twnYiBchZlaTa7E4p0dHXAJoW6A` y ratificó la ruta `C:\Users\25fel\.ssh\LightsailDefaultKey-us-east-1.pem`; contraste de solo lectura con `authorized_keys` del sandbox (`ubuntu` y `root`, `ssh-keygen -lf`): ambas entradas `LightsailDefaultKeyPair` tienen la MISMA huella. Detalle previo: | Huella pública derivada localmente: `SHA256:fKote/apz6R5bUg7twnYiBchZlaTa7E4p0dHXAJoW6A` (MD5 `32:04:09:fb:17:74:1d:d5:ae:5d:f1:a1:46:c7:83:43`), RSA 2048, `~/.ssh/LightsailDefaultKey-us-east-1.pem`. `aws lightsail get-key-pair` no encuentra ese nombre (la clave es de la cuenta/ámbito de Lightsail por defecto o fue importada), así que la comparación con el registro de AWS queda a cargo del propietario |
| GA-5 SSH | **PASS** 2026-12-19 | sesión previa (`ubuntu`, `ip-172-26-6-183`, `enabled`, `readlink -e /srv/bakata/current`) |
| GA-6 consola | **Ratificado** por equivalencia del canal API (decisión del propietario, simplificación C8) | referencia de la ratificación; sin captura de consola exigida |
| GA-7 bloqueo/restauración | **Acreditado** (sesión previa del propietario) | incorporar `t_lockout`, `t_restored` y transcript retenidos al índice |
| GA-8 tiempos | **Acreditado** (sesión previa) | `recovery_minutes <= 60` desde las marcas UTC retenidas; copiar valores al acta |
| GA-9 disponibilidad | **Ratificado** (disponibilidad asíncrona del propietario) | referencia de la declaración |
| GA-10 ciclo SSM-independiente | **PASS del ensayo automatizado, alcance puntero+journal** 2026-12-19 20:12:19Z–20:12:31Z (12 s, `recovery_minutes` ≈ 0,2 ≤ 60) | Con SSM `inactive`+`masked` y `/root/.aws/credentials` retirada (S-4 PASS), el ejecutor real (`bakata_prod_release_executor`, sha `d36bc93c…cc4b`) hizo: `recover()` con journal limpio → `nothing-to-recover`; install de la release B → `succeeded` (`runtime-callback`); estado interrumpido que bloquea una instalación nueva (`reconciliation-required`) y `recover()` → `rolled-back` con marcador retirado; rollback a la release A → `succeeded`; journal final `succeeded`, activación `active`, ledger 2 filas. `unmask`+`start` y credencial restaurada con `sha256sum -c` OK; `current` real del sandbox sin cambios (`5d6b2a1e…`). Evidencia: `D:\Bakata-Evidence\ga10-20261219T201219Z\` (`rehearsal.json` sha256 `A6904B96…7521`, `marks.log`). **Límites declarados:** sin estado comercial (el sandbox no tiene Docker/WordPress; `commercial_recovery_verified=false`), aislado en `--base /var/lib/bakata/ga10/…` y sin ruta pull (sin aprobación firmada, latch ni broker) |
| GA-11 acta | este documento | firma titular + propietario, declaración «suplente NO se cumple» |

## Precondiciones técnicas (estado verificado)

| Precondición | Estado | Fuente |
|---|---|---|
| Broker Lambda `bakata-control-pull-session-broker` | **Desplegado**, `Active`, modificado 2026-12-19T18:58Z | `aws lambda get-function-configuration` (lectura) |
| Trust de `BakataControlProductionCloseout` | **Aplicado**: único principal el rol broker, tag `bakata:purpose=release-pull-closeout`, sin transitive tags | `aws iam get-role` (lectura); inline `ProductionCloseoutCustodyOnly` presente |
| Código pull/closeout/rollback/pines | Full CI `50528093962` en `43b50b71` | Engram #14 |
| PA-7b lado host | Unidades `bakata-attest-{verifier,observer}@`, entry cerrado y plan de aprovisionamiento en `25765c37`; `systemd-analyze verify` rc 0 (WSL); 12+8 pruebas OK | este bloque |
| PA-7b acto en el host / K2 | **Ratificado por el propietario (2026-12-19): diferir la independencia física del host atestador exclusivamente en el sandbox (decisión MVP).** Se conserva la separación de identidades, claves y permisos (usuarios `bakata-verifier`/`bakata-observer`, custodia 0700 propia). **SC-1 NO se declara satisfecho**; queda como excepción acotada al sandbox, no aplicable a PROD. Host de claves nuevo: no se generó ninguna clave; la custodia existente (`/etc/bakata-sbx/custody`: host-identity, verifier-attestation, observer-attestation, root 0600) se revisa antes de cualquier ceremonia | acto del propietario con sus claves |
| Alcance de GA-10 | PASS **solo** para: puntero, journal y recuperación aislada (`--base`), con SSM masked. NO cubre estado comercial ni ruta pull | evidencia en `D:\Bakata-Evidence\ga10-20261219T201219Z\` |
| Cierre C8 vs acreditación funcional A12-4 | El cierre de C8 (enmienda, GA-1…GA-11) no equivale a la acreditación funcional completa de A12-4. Faltan por la ruta pull real: broker→STS→sesión pull, poller→señal→`.path`, `release.stage`/`release.install` con aprobación firmada y latch, recibo y publicación a Control S3, observación `observe/host-health` aprobada, y rollback con dos aprobaciones de personas distintas (o su equivalente MVP decidido), todo contra Control Bakatá real | este documento |
| Ancla | **Renovada** 2026-12-19T~20:05Z (anchored_at 1797710715, ledger_seq 2, `prev_anchor_sha256` = `b9769687…2353` del ancla anterior, claves idénticas, `updated_at` 1797630700→1797710715). Firmada por el propietario; instalada en `/etc/bakata-sbx/registry` (sha anchor `00037b93…1278`, `sha256sum -c` OK, root 0400) y en `/etc/bakata/host-agent/owner-keys.json` (sha `bdd1277a…ac3d`). Copias previas conservadas como `*.pre-renewal-20261219`. Próxima renovación: ≤24 h | salida en `D:\Bakata-KeyCustody\block-c8-sandbox-v2-renewal-20261219` |

## Plantilla Anexo B (campos a completar con las evidencias retenidas)

Titular: Ardi. Propietario: ⟨nombre⟩. ¿Titular = propietario?: ⟨sí/no⟩. **Suplente: NO DESIGNADO; el requisito de suplente NO se declara cumplido por esta acta.** Límites: no cubre PROD, no acredita el canal pull ni el rollback pull fuera de lo medido en el ensayo. Desviaciones declaradas: (a) sin suplente; (b) clave persistente con custodia ⟨…⟩; (c) firma en dos capacidades ⟨sí/no⟩; (d) `cloudtrail:LookupEvents` sin restricción por recurso (R-B). Cierre: regla de firewall restaurada y verificada ⟨sí/no⟩.

Firma del titular: ⟨…⟩  Firma del propietario: ⟨…⟩  Revisión independiente: ⟨nombre / «NO DISPONIBLE»⟩.

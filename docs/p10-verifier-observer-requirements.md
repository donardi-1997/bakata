# P-10 — requisitos de verifier/observer y de los pines de Control

**Estado al 2026-12-19: análisis de requisitos; NO-GO para activar nada.** Este
documento no crea, instala, habilita ni arranca servicios, no toca el sandbox,
no escribe claves ni pines y no concede ninguna autorización. Solo lee evidencia
existente y propone el camino mínimo.

> **Actualización 2026-12-19 (decisión del propietario): el §3 queda
> DESCARTADO.** La sustitución de verifier y observer por firmantes humanos fuera
> de línea **no** se adopta; se conserva C8-AMD-1 ratificado. La solución vigente
> es la de servicios deterministas independientes, con claves separadas y
> custodia fuera del host del ejecutor: ver
> `docs/p10-independent-services-design.md` (resuelve R-2 y R-5 y fija las ocho
> autorizaciones, §6) y `docs/a12-final-signature-dossier.md`. Los §1 (hechos E1–E9),
> §2 (requisitos R-1…R-7, con los matices de la tabla de §0 del nuevo documento),
> §5 y §6 siguen vigentes. Este texto original no se reescribe: se conserva como
> registro.

**Nombre `P-10`.** En `docs/broker-unit-and-a12-window.md` §1.2, *P-10* es la
«revisión independiente del SHA integrado y del diff de IAM/bucket». Aquí
*P-10* es el prerrequisito homónimo de la captura
`run5/preconditions/P1-P10-host-readonly.txt` §P10: independencia, registro,
pinning y procesos de las identidades **verifier** y **observer**. No se
sustituyen: este documento no aporta el dictamen de revisión independiente.

Fuentes: `%TEMP%\opencode\l4-evidence\run5\preconditions\` (captura
2026-12-19T10:00:05Z), lectura SSH solo lectura del sandbox
(2026-12-19T11:22Z), `infra/host-agent/host_agent_ed25519.py`,
`infra/ops-control/release_pull_closeout.py`,
`infra/ops-control/release_dual_approval.py`,
`docs/host-agent-ed25519-custody.md`, `docs/host-agent-ed25519-contract.md`,
`docs/c8-installed-evidence-and-bc-status.md` (BC-7).

## 1. Estado verificado

| # | Hecho | Evidencia |
|---|---|---|
| E1 | El registro tiene **4 claves, 4 propósitos, 4 `key_id` y 4 huellas distintas**: `owner-authorization-1-e431a1ee26ae`, `verifier-attestation-1-9f17e610a7be`, `host-identity-1-d4fd8791bac7`, `observer-attestation-1-9e928ffc7234`; ninguna revocada; vigencia 2026-12-18T21:46:40Z → 2026-12-25T21:51:40Z | `registry-owner-keys.public.json` (SHA-256 `e94e8014649415410fbc451a11515db20cb8e50bffa2cb67709a1b82d0bc7efc`, **igual** al `/etc/bakata-sbx/registry/owner-keys.json` del sandbox) |
| E2 | Paquete público ↔ registro: para las 4 claves, huella = SHA-256 de los 32 bytes, clave del registro = clave del paquete, sufijo del `key_id` = huella[:12] | `public-keys.public.json` (`/etc/bakata-sbx/public-keys.json` SHA-256 `c32cd98953fefe18350846b835377098c869cef825ec3b66b8b668f11523488b`); script offline de esta tarea (§6) |
| E3 | Independencia **a nivel de clave** del observer frente a owner/verifier/host-identity | `P10-offline-independence-check.txt` y re-ejecución §6 (`check_observer_independence`) |
| E4 | Ancla presente: `anchor.json` (root 0400, 510 B, SHA-256 `b9769687234bdc9437eb32f0f755851f7a6dfe163d8d3de00f3fedb26f162353`), `ledger_seq=1`, `prev_anchor_sha256` = ceros, `anchored_at` 2026-12-18T21:51:40Z, firmada por `owner-authorization-1-e431a1ee26ae`, `keys_sha256` = SHA-256 del registro. También `updated_at_floor.json` y `SHA256SUMS` (root 0400; contenido no leído) | lectura SSH 11:22Z |
| E5 | Custodia **en el sandbox**: `/etc/bakata-sbx/custody/{host-identity,verifier-attestation,observer-attestation}/private-key.enc` (root, 0600, 519/526/526 B, directorios 0700, 2026-12-18T22:03Z). **No hay** custodia de `owner-authorization` en el sandbox | `P1-P10-host-readonly.txt` §P10.1; lectura SSH 11:22Z |
| E6 | **No hay unidades ni procesos** verifier/observer: `systemctl list-unit-files`, `list-units --all` y `ps` sin coincidencias (rc 1 en las tres) | lectura SSH 11:22Z; `P1-P10-host-readonly.txt` §P10.2 |
| E7 | Existe el contrato de enlace con Control: `registry_matches_pins(registro, pinned_keys)` exige coincidencia bidireccional por huella, misma vigencia y mismo estado de revocación; `host-identity` **no** se pinea (D-E4) | `host_agent_ed25519.py:245-295` |
| E8 | El cierre pull exige `pinned_keys["verifier"]` y `pinned_keys["host-identity"]` (esta última como **lista de exclusión**, no raíz de confianza) y rechaza con `evidence-observer-independence-unavailable` si falta alguna; el observer no puede ser propietario ni coincidir en huella con verifier/host-identity/owner | `release_pull_closeout.py:553-606` |
| E9 | Los pines viven **fuera del dossier, del runner y del host**; el módulo de aprobación «nunca firma y no contiene material de clave» | `release_dual_approval.py:1-26` |

**Corrección de lectura.** La línea `sha256sum … anchor.json'$'\r': No such file`
de `P1-P10-host-readonly.txt` §P10.3 es un artefacto de CRLF del comando de
captura, no ausencia del ancla (E4). No debe citarse como hallazgo.

## 2. Requisitos pendientes

| ID | Requisito | Estado | Qué falta |
|---|---|---|---|
| R-1 | **Identidades separadas de las 4 claves**: 4 ficheros, 4 passphrases distintas, 4 custodios; ninguna clave bajo dos propósitos | Parcial | A nivel público, cumplido (E1–E3). **No verificable desde aquí:** que las 4 passphrases sean distintas y estén fuera del host, y las **identidades humanas** (`observer_identity` ≠ `owner_identity` ≠ `verifier_identity`): `check_observer_independence` solo se probó con tokens de relleno. Falta un registro firmado de quién custodia cada clave |
| R-2 | **Custodia coherente con el contrato**: verifier = «distinto del solicitante y del ejecutor»; observer = «independiente»; el owner **fuera** del sandbox | Hallazgo | Las claves cifradas de verifier y observer están en el **mismo host** (root, `/etc/bakata-sbx/custody`) donde corre el flujo del ejecutor. Cifradas y sin passphrase en el host no son un compromiso inmediato, pero root del host puede copiarlas y atacar fuera de línea; contradice «custodio propio» para esos dos roles (`host-agent-ed25519-custody.md` §Custodia por identidad). Decisión pendiente: ¿son un ensayo de ceremonia (aceptable) o la custodia definitiva (no)? |
| R-3 | **Registro vigente y anclado**: registro + ancla + floor + trust (`host_epoch`, watermark, `max_anchor_age`) instalados y verificados con `verify_anchor` antes de cada claim | Parcial | Registro, ancla y floor presentes (E4). **No hay documento de trust** en `/etc/bakata-sbx/registry/` (solo `anchor.json`, `owner-keys.json`, `updated_at_floor.json`, `SHA256SUMS`); no se verificó la firma del ancla contra el trust. **Reloj:** la matriz de dependencias fija ancla de 24 h (`host-agent-pull-dependency-matrix.md` C6) y el código admite ≤7 d; con `anchored_at` 2026-12-18T21:51:40Z, una política de 24 h vence ≈ **2026-12-19T21:51Z** y las claves vencen 2026-12-25T21:51:40Z |
| R-4 | **Pinning en Control**: `pinned_keys` con `owner`, `verifier`, `observer` y la lista `host-identity`, obtenido por un canal independiente del host | Pendiente | No consta ningún `pinned_keys` real en los registros; BC-7 lo declara «no verificado» y no existe un asistente en `scripts/` que mapee `public-keys.json` → `pinned_keys`. Control **no** conserva pin alguno que se haya podido comparar con el registro del host |
| R-5 | **Procesos vivos**: qué debe estar activo para que verifier/observer actúen | Sin definir | El contrato define **firmas** (`verifier-attestation`, `observer-attestation`), no daemons. No se localizó en el checkout código de producción que firme esas atestaciones (la búsqueda de `Ed25519PrivateKey`/`.sign(` en `*.py`, truncada a 40 resultados, solo mostró ceremonia, firma de registro y pruebas) ni plantillas `systemd` verifier/observer |
| R-6 | **Evidencia**: prueba de que registro, pines y firmantes funcionan juntos (reclamo válido pasa; registro antiguo, ancla caducada, clave revocada, propósito cruzado y secuencia repetida fallan) | Parcial | Hay vectores offline (`test_bci_host_agent_ed25519.py`) y la comprobación de §6; falta la prueba en sandbox con pines de Control reales (`host-agent-ed25519-custody.md`, paso 8 «Probar en sandbox») |
| R-7 | **Formato de los pines**: el registro usa base64 URL-safe sin relleno y epoch; los pines esperan base64 estándar, ISO-8601 con zona y `revoked` booleano | Resuelto en offline | La conversión de §6 satisface `registry_matches_pins`; no se ejercitó `release_dual_approval._pinned_entry` con ellos |

## 3. Solución mínima sin infraestructura nueva (DESCARTADA el 2026-12-19; registro histórico)

Principio: **verifier y observer son roles de firma humanos fuera de línea, no
servicios**. No se instala ninguna unidad, daemon, bucket, rol, cuenta ni host.

1. **Decidir** (propietario): verifier y observer firman como *ceremonia
   puntual* en la máquina de su custodio, con su propia passphrase; el host solo
   recibe material **público** (registro, ancla, floor, trust). Esto cierra
   BC-7 sin código nuevo y evita R-5.
2. **Custodia (R-2):** conservar en el sandbox únicamente `host-identity`
   (custodia propia del host, D-E4). Entregar `verifier-attestation` y
   `observer-attestation` a sus custodios y retirar sus `private-key.enc` del
   host *por el acto autorizado de §4*. Hasta entonces, tratar el sandbox como
   **ensayo**: sus firmas de verifier/observer no cuentan como independientes.
3. **Pines (R-4):** el operador de Control deriva `pinned_keys` **desde el
   paquete público de la ceremonia offline** (no desde la copia del host) y lo
   guarda fuera del repo y del host. Esqueleto derivado y comprobado en §6:
   `{owner, verifier, observer: {key_id: {public_key_b64, fingerprint, revoked,
   valid_from, valid_until}}, host-identity: {key_id: {fingerprint}}}`, con las
   cuatro huellas de E1. `host-identity` solo como exclusión.
4. **Comprobar (R-6):** `registry_matches_pins(registro, pinned_keys)` debe
   devolver las 3 huellas (owner/verifier/observer) y fallar con
   `control-pin-missing`, `control-pin-validity-mismatch`,
   `control-pin-revocation-mismatch` y `control-pin-not-in-host-registry` ante
   las mutaciones de §6. Es una comprobación local, sin red ni claves.
5. **Registro/ancla (R-3):** antes de cualquier uso, comprobar edad del ancla
   frente a la política vigente (24 h) y, si hay que renovar, hacerlo por la
   ceremonia offline existente (`scripts/offline_registry_sign.py`, ancla
   encadenada, época avanzada si cambia el registro). La renovación es un acto
   del propietario fuera de este documento.
6. **Identidades (R-1):** registrar por escrito (fuera de Git) quién custodia
   cada clave y los tres `*_identity` que se firmarán, y ejecutar
   `check_observer_independence` con esos tokens reales.
7. **Proceso vivo:** ninguno. Si más adelante se quiere un servicio, es otra
   decisión con diseño y autorización propios (§4, punto 7).

## 4. Autorización adicional necesaria antes de activar cualquier servicio

> Reformulada para el modelo de servicios, agrupada y justificada (ratificación
> de diseño frente a mutación real) en `docs/p10-independent-services-design.md`
> §6; la tabla siguiente se conserva como registro original. La fila 1 queda
> decidida (servicio) y la fila 7 se activa.

Ningún elemento de esta lista está concedido. Cada acto es un límite
independiente; aprobar uno no aprueba otro, y un GO de sandbox no se traslada a
PROD.

| # | Acto que requiere autorización escrita del propietario | Necesario para |
|---|---|---|
| 1 | Decisión de modelo: verifier/observer como firma offline (§3-1) frente a servicio | Cerrar BC-7/R-5 |
| 2 | Retirada de `verifier-attestation` y `observer-attestation` de `/etc/bakata-sbx/custody` y entrega a custodios (con copia de hash; sin borrar estado de ejecución) | R-2 |
| 3 | Instalación/actualización de registro, ancla, floor y **trust** en el host (`/etc/bakata-sbx` o la ruta de política), con SHA, ventana UTC y rollback | R-3 |
| 4 | Entrega a Control del `pinned_keys` y su custodia fuera del host | R-4 |
| 5 | Renovación del ancla o rotación de claves (avanza época; no revoca sesiones AWS vivas) | R-3 si vence |
| 6 | Prueba en sandbox con pines reales (reclamo válido + 5 negativos de R-6) | R-6 |
| 7 | **Solo si se elige servicio:** diseño revisado, unidades/usuarios dedicados, IAM de lectura, `systemd-analyze verify`, ventana propia, revisión independiente (P-10 homónimo del §1.2) y dictamen; arranque en un acto aparte | R-5 |
| 8 | Para **PROD**: acto separado, nuevo SHA, nueva ventana, readback; ningún elemento de este análisis se traslada | — |

Condiciones que **bloquean** la activación (STOP): custodio de verifier/observer
sin registrar; ancla vencida según la política; `pinned_keys` derivado del host
y no del paquete offline; observer con la misma identidad humana que owner o
verifier; cualquier clave privada o passphrase en Git, en chat o en el diff; uso
de SSM/SSO/credenciales de operador en la prueba.

## 5. Relación con L4-e y el instrumento retenido

L4-e tiene **PASS de acreditación previa**; la **limpieza efectiva sigue
pendiente por `ACT-L4-RETAIN`** y el instrumento (nodo SSM, rol
`bakata-sbx-c8-ssm`, trail `bakata-sbx-c8-ssm-trail`, `amazon-ssm-agent` activo
desde 2026-12-19T11:00:21Z) **sigue vivo en el sandbox**. Esto es independiente
de P-10: no habilita ni bloquea los requisitos de §2, pero el sandbox no puede
presentarse como «limpio» ni como entorno de A12 mientras el acto de limpieza
no se ejecute y registre.

## 6. Verificación offline realizada (sin red, sin claves, sin escrituras)

Script auxiliar fuera del repo (`%TEMP%\opencode\p10-offline-pins-check.py`),
ejecutado con `python -I` sobre el commit `3ad63a1c` y los ficheros públicos de
`run5/preconditions/`:

| Comprobación | Resultado |
|---|---|
| SHA-256 del registro local | `e94e8014…bc7efc` = el del host |
| 4 claves: huella, clave del registro, sufijo de `key_id` | las 4 correctas |
| `registry_matches_pins` con los pines derivados | OK: `owner` `e431a1ee…db4d4`, `verifier` `9f17e610…8e49`, `observer` `9e928ffc…34f2` |
| Mutación: falta rol `observer` | `control-pin-missing` |
| Mutación: `valid_until` del verifier desplazado | `control-pin-validity-mismatch` |
| Mutación: `revoked=true` en el owner | `control-pin-revocation-mismatch` |
| Mutación: pin no revocado ausente del registro | `control-pin-not-in-host-registry` |
| `check_observer_independence` (tokens de relleno) | OK `observer-attestation-1-9e928ffc7234` |

Límites: no prueba los pines **reales** de Control (no existen en los
registros), no verifica la firma del ancla ni el trust, no firma nada y no
sustituye la prueba en sandbox (R-6).

# Host Agent Ed25519: custodia, ceremonia, ancla y vinculación con Control

Estado: **candidato offline, NO-GO para ejecución.** Este documento complementa
`docs/host-agent-ed25519-contract.md` (qué se firma) con lo que faltaba: cómo
el runtime impone el ancla antes de cada claim fresco, qué custodia exige, la
ceremonia de generación/rotación/revocación y la vinculación entre el registro
del host y los pines de Control (D-E2…E7). No se generó ninguna clave ni se
escribió ninguna custodia.

## 1. Qué impone el runtime (P1-6)

`host_agent_owner_approval.verify` ya no se limita a `verify_act(live=True)`.
Cuando la fuente de claves es el cargador real `load_registry` (o se inyecta un
`load_trust`), **antes de cada claim fresco** exige, en este orden:

1. registro `owner-keys.json` leído de nuevo, nunca el que viaja con la
   aprobación;
2. `owner-trust.json` (raíz): `registry_sha256` esperado,
   `registry_updated_at_floor`, `max_anchor_age` (≤ 7 días), `host_epoch` y
   `watermark` por `key_id`;
3. ancla cabeza `owner-anchor.json` (y, opcional, `owner-anchor-previous.json`)
   verificada con `verify_anchor`: firma de la clave de propietario vigente, digest
   del registro igual al anclado **y** al esperado, `updated_at` ≥ floor
   (rechazo de registro restaurado), antigüedad ≤ máximo, no del futuro, cadena
   por hash/secuencia/tiempo con la ancla previa;
4. época: el set de custodia queda **ligado a la época del Host que firma el
   propietario** (la época viaja en la aprobación fresca de Control, que un
   restore del host no puede rehacer): una entrega de época menor que la del
   trust se rechaza (`owner-watermark-epoch-regression`) y una **mayor también**
   (`owner-trust-stale-epoch`): registro, trust y ancla restaurados juntos son
   mutuamente coherentes y recientes, pero no fueron instalados para la época
   vigente. La misma época aplica el watermark por clave (`sequence-replay`).
   Toda rotación o revocación **avanza la época** e instala un set nuevo; el
   helper offline `owner_approval.check_trust_succession(anterior, nuevo)` exige
   que un trust con registro/floor/edad máxima distintos tenga época estrictamente
   mayor, que floor y época no retrocedan y que, dentro de una época, el
   watermark solo crezca;
5. recién entonces `verify_act(..., watermark, live=True)`.

Cualquier fallo de 1-4 es **`RegistryUnavailable`**: el reclamo se rechaza y
queda recuperable (la custodia, no la aprobación, es lo que falla); no se pone
en cuarentena una aprobación válida porque el ancla caducó. Los ficheros se
leen con descriptores relativos, `O_NOFOLLOW`, propietario root y sin escritura
de grupo/otros en cada directorio y fichero. En Windows y fuera de POSIX el
cargador real falla cerrado.

La fuente inyectada en proceso (`load_keys=` distinto del cargador real) sigue
sin ancla: es la costura de las fixtures offline y solo es alcanzable desde
código del propio proceso. `host_agent_cli.py` construye
`ApprovalReader(client, host_id, now=now)` sin inyectar claves, es decir, usa el
cargador real y por tanto el modo estricto.

**El watermark es un floor escrito por ceremonia**, no un contador mutable del
verificador: el reemplazo por `(host_epoch, sequence)` del runtime
(`high-water.json`) sigue protegiendo tras el claim. Un floor desactualizado solo
permite lo que el high-water ya rechaza; uno adelantado rechaza de más.

## 2. Ficheros de custodia en el host

Todos bajo `/etc/bakata/host-agent/`, propietario `root:root`, modo `0644`
(o `0640`), directorio sin escritura para grupo/otros. Se instalan juntos y en
este orden: registro, trust, ancla; el reclamo falla cerrado mientras falte
cualquiera.

| Fichero | Contenido | Quién lo escribe |
|---|---|---|
| `owner-keys.json` | `bakata-host-agent-ed25519-registry-v1`, canónico | ceremonia, root |
| `owner-trust.json` | `bakata-host-agent-owner-trust-v1` (`owner_approval.trust_document`) | ceremonia, root |
| `owner-anchor.json` | ancla cabeza firmada por la clave de propietario | ceremonia, root |
| `owner-anchor-previous.json` | ancla anterior (opcional, para la cadena) | ceremonia, root |

El ancla se publica además **fuera del conjunto restaurable del host** (canal
de Control separado, runbook bloque 2). Una copia restaurada del host con un
registro antiguo falla por digest y por floor.

## 3. Ceremonia

Prerrequisito: ratificación escrita de D-E1…D-E7 (§5), identidades
inmutables, conflicto de interés declarado y custodia separada de propietario y
verificador.

1. **Generar** cada clave en la estación offline de su titular (comandos del
   runbook, bloque 2), nunca en el host, CI, S3 ni Git. Exportar los 32 bytes
   `Raw` públicos; la huella es SHA-256 de esos bytes, no del PEM/DER.
2. **Registro nuevo**: añadir la entrada (`key_id = <propósito>-<generación>-<huella12>`,
   vigencia, `revoked_at: null`) con `updated_at` mayor.
3. **Comprobar sucesión** offline:
   `host_agent_ed25519.check_registry_succession(anterior, nuevo)` — exige
   `updated_at` creciente, ninguna clave eliminada ni alterada y ninguna
   revocación levantada o movida. Un registro restaurado nunca es sucesor.
4. **Vincular con Control**: `registry_matches_pins(registro, pinned_keys)` con los
   pines `owner`/`verifier` de `release_dual_approval` que Control posee fuera del
   dossier: cada clave de propietario/verificador del host debe estar fijada por
   huella en el mismo rol con la misma vigencia y estado de revocación, y todo
   pin de Control no revocado debe existir en el registro. Las claves
   `host-identity` son solo del host (D-E4) y no se pinean en Control. Si falla,
   no se instala nada.
5. **Trust**: `trust_document(registro, updated_at_floor, max_anchor_age,
   host_epoch, watermark)` calcula `registry_sha256` y valida cotas.
6. **Ancla**: el propietario firma una ancla nueva (`ledger_seq` y `anchored_at`
   crecientes, `prev_anchor_sha256` = hash de la anterior, `keys_sha256` = digest
   del registro nuevo). Verificarla con `verify_anchor` contra el registro y el
   trust *antes* de copiarla.
7. **Instalar** registro, trust y ancla (§2), por canal root separado de la
   emisión, y publicar el ancla en el canal externo.
8. **Probar** en sandbox: reclamo válido pasa; rechazo con registro antiguo,
   ancla caducada, clave revocada, propósito cruzado y secuencia repetida (las
   pruebas offline de `scripts/test_bci_host_agent_ed25519.py` son los vectores).

### Rotación, revocación y rollback

- **Rotación**: nuevo `key_id`; la saliente se revoca (`revoked_at`) pero se
  conserva en el registro; firmas anteriores a la revocación conservan validez
  histórica, pero el reclamo fresco exige clave vigente (`live=True`).
- **Revocación inmediata** (sospecha, cambio de persona o de máquina): registro
  nuevo con `revoked_at`, trust nuevo (floor/digest) con **época avanzada**
  (comprobado con `check_trust_succession`) y ancla nueva; Control opera ya con
  esa época. La revocación **no** revoca sesiones AWS vivas.
- **Rollback**: no se restaura una versión anterior del registro: se publica
  uno nuevo. Restaurar un registro viejo es exactamente lo que el floor, el
  digest y —para un restore completo del set— la época firmada por el
  propietario rechazan. **Límite residual**: un restore completo dentro de la
  *misma* época (sin que ninguna rotación la haya avanzado) sigue siendo
  coherente; por eso toda revocación debe avanzar la época, y el ancla no puede
  tener más de `max_anchor_age` (≤ 7 días).
- Cambiar de PKI de AWS y de clave Ed25519 son actos distintos (D-E7).

## 4. Qué está implementado y verificado

| Control | Evidencia (offline) |
|---|---|
| Ancla, floor, digest y watermark antes de cada claim | `OwnerAnchorGateTests` |
| Cargador real estricto sin trust inyectado | `test_production_loader_is_strict_without_any_injected_trust` |
| Rechazo de registro restaurado/editado/rollback | `test_restored_registry_*`, `test_registry_edited_*`, `test_registry_rollback_*` |
| Restore completo del set de custodia de una época anterior | `test_a_restored_custody_set_from_an_older_epoch_is_refused` |
| Sucesión de trust (época avanza si cambia el registro) | `test_trust_successor_must_advance_the_epoch_when_the_registry_changes` |
| Sucesión del registro sin levantar revocaciones | `RegistryCeremonyTests` |
| Vinculación host↔pines de Control en ambos sentidos | `test_binding_failures_are_specific` |

No está implementado (requiere autorización o decisión): generar claves, firmar
anclas reales, instalar los ficheros, publicar el canal externo y cualquier
verificación contra el host real.

## 5. Decisiones del propietario (D-E2…D-E7) y recomendación

| ID | Recomendación mínima | Estado |
|---|---|---|
| D-E2 | Titular con hardware/offline; sin delegado implícito; respaldo sellado y umbral solo por acta | pendiente |
| D-E3 | Verificador humano independiente, UUID inmutable, rol de solo lectura; nuevo `key_id` al reemplazarlo | pendiente |
| D-E4 | No exigir clave `host-identity` exportable; si se pide, acto separado con custodia root no exportable | pendiente |
| D-E5 | Congelar esquemas, bytes, dominios y vectores del código vigente | vectores offline presentes |
| D-E6 | Registro/ancla fuera de banda, floor durable, vigencia y revocación fail-closed; fijar plazos y custodios | **nueva decisión**: ver §6 |
| D-E7 | Mantener Ed25519 y PKI AWS separados | pendiente |

## 6. Riesgo operativo nuevo que exige decisión

El ancla **debe ser reciente** (`max_anchor_age` ≤ 7 días) y la firma la hace la
clave de propietario. Con custodia offline, eso obliga a una cadencia de
re-anclaje: si caduca, **ningún claim fresco** se admite (falla recuperable y
cerrada, no un incidente de seguridad). Decisiones necesarias antes del GO:
(a) cadencia y responsable del re-anclaje; (b) si el ancla se firma con una
clave de propósito propio en lugar de la de propietario (hoy
`verify_anchor` resuelve `owner-authorization`); (c) quién rota el floor tras
una revocación; (d) valor de `max_anchor_age`. Hasta decidirlas el modo
estricto sigue siendo correcto, pero operativamente rígido.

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

### Custodia por identidad: cuatro propósitos independientes

La ceremonia (`scripts/offline_key_ceremony.py`) genera **cuatro** claves
aleatorias e independientes, una por propósito del registro del runtime
(`PURPOSES`): `owner-authorization`, `verifier-attestation`, `host-identity` y
`observer-attestation`. El observador **no** reutiliza `host-identity`: firma
con su propia clave y el runtime exige independencia de claves
(`reused-public-key`, `check_observer_independence`).

| Identidad | Fichero cifrado | Passphrase | Quién lo guarda |
|---|---|---|---|
| owner-authorization | `private-key.enc` (una clave) | propia | propietario, **disco fuera del sandbox** (C:/D: de su equipo) |
| verifier-attestation | `private-key.enc` (una clave) | propia | verificador independiente |
| host-identity | `private-key.enc` (una clave) | propia | custodio del host (acto separado, D-E4) |
| observer-attestation | `private-key.enc` (una clave) | propia | servicio observador |

Reglas que el código impone (no son solo convención):

- **Un fichero y una passphrase por identidad.** Las cuatro passphrases deben
  ser distintas (≥ 12 caracteres, no repetitivas); una passphrase repetida
  falla la ceremonia. Un fichero contiene exactamente una clave; ningún
  fichero contiene material de otra identidad.
- **Directorios separados y no anidados** (`--custody-dir PURPOSE=DIR`; por
  defecto `ROOT/custody/<propósito>`). La custodia del propietario se coloca
  fuera del sandbox con `--custody-dir owner-authorization=D:\...` y se protege
  con `--forbid-owner-under <raíz del sandbox>`, que aborta si queda dentro.
- **Cada servicio recibe solo la suya**: su directorio con `private-key.enc`
  más el paquete público (`public-keys.json` + `SHA256SUMS`). Con ello puede
  comprobar su identidad (`--verify-restore --only <propósito>`), no las demás.
- **Sustitución e intercambio detectados**: el propósito viaja en claro y
  dentro del token cifrado; al abrir se exige que coincidan entre sí y con la
  clave pública publicada de ese propósito. Un fichero de `host-identity` en la
  ranura de observador o propietario, un cambio de etiqueta o un re-sellado con
  la clave del host bajo otro propósito se rechazan. La passphrase de una
  identidad no descifra la de otra.
- **Sin reutilización**: el paquete público rechaza la misma clave bajo dos
  propósitos antes de tocar ninguna custodia; el registro firmado lo rechaza
  además el runtime (`reused-public-key`).
- **Nada se sobrescribe**: todos los ficheros se crean con `O_EXCL` y la
  ceremonia revierte lo creado si falla. Un directorio con el antiguo
  `private-keys.enc` (tres claves) o un `public-keys.json` previo se rechaza.
  Use siempre directorios nuevos.

Firma del registro (`scripts/offline_registry_sign.py`):

```
python scripts/offline_registry_sign.py --owner-custody <dir propietario> \
    --public <ROOT de la ceremonia> --out <dir nuevo> [--previous <dir>]
```

Pide **una sola** passphrase (la del propietario). Solo descifra la custodia
del propietario; las otras tres claves entran como claves **públicas**
verificadas del paquete público, de modo que ni el verificador, ni el host, ni
el observador necesitan estar presentes. El registro de cuatro claves, el ancla
(firmada por `owner-authorization`, `keys_sha256` = digest del registro) y el
floor (`updated_at_floor` = `updated_at` = `anchored_at`) se validan con
`Registry.from_document`, `verify_anchor`/`verify_anchor_chain` del runtime
antes de escribir nada.

**Evidencia del registro de tres claves.** El conjunto anterior (tres
propósitos, observador firmando con `host-identity`) se conserva como evidencia
inmutable: no se reescribe ni se reutiliza su directorio. El set de cuatro claves
se firma en un directorio **nuevo**; con `--previous <evidencia>` las claves
antiguas se arrastran byte a byte, las nuevas se añaden (generación siguiente
para los tres propósitos previos, generación 1 para observador), la ancla
encadena y el floor no retrocede. Las claves antiguas siguen vigentes hasta
que una rotación posterior las revoque; esa rotación **avanza la época** (§3).
Instalar el nuevo set en el Host sigue siendo un acto aparte, con autorización
y sandbox previo.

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
| Cuatro identidades, un fichero y una passphrase cada una | `scripts/test_offline_key_ceremony.py` |
| Passphrase cruzada, sustitución y reutilización de clave rechazadas | `test_cross_access_*`, `test_identity_substitution_*`, `test_same_key_under_another_purpose_*` |
| Registro de cuatro claves aceptado por el runtime, ancla y floor coherentes | `scripts/test_offline_registry_sign.py` |
| Evidencia de tres claves intacta y sucedida | `test_three_key_evidence_is_kept_and_succeeded` |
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

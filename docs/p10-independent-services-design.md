# P-10 revisado — verifier y observer como servicios deterministas independientes

**Estado al 2026-12-19 (11:45Z): DISEÑO PARA RATIFICACIÓN. NO-GO para crear,
instalar, habilitar o arrancar nada.** Este documento no crea hosts, claves,
roles, usuarios ni unidades, no escribe pines ni registros, no toca AWS ni el
sandbox y no concede ninguna autorización. Solo lee evidencia existente y
propone el camino mínimo. Sin BAB/BBR.

**Decisión del propietario que lo motiva (2026-12-19, comunicada en el encargo).**
Queda **descartada** la sustitución de verifier y observer por firmantes
humanos fuera de línea (`docs/p10-verifier-observer-requirements.md` §3,
puntos 1, 2 y 6). Se **conserva C8-AMD-1** como ratificado (ver
`docs/a12-final-signature-dossier.md` §2: el registro firmado no consta en el
checkout; este documento no lo sustituye). La solución debe ser compatible con
**servicios deterministas independientes**, con **claves separadas** y
**custodia fuera del host del ejecutor**.

**Nombre `P-10`.** Igual que en el documento original: aquí `P-10` es el
prerrequisito de la captura `P1-P10-host-readonly.txt` (independencia, registro,
pinning y procesos de verifier/observer). No es la «revisión independiente del
SHA» de `broker-unit-and-a12-window.md` §1.2 (a esa se la llama **P-10 homónimo**).

## 0. Qué cambia y qué se conserva

| Elemento de `p10-verifier-observer-requirements.md` | Estado tras la decisión |
|---|---|
| E1–E9 (hechos verificados) | **Se conservan** tal cual |
| R-1 Identidades separadas | Se conserva a nivel de clave (E1–E3). Cambia el sujeto: la «identidad humana» pasa a ser una **identidad de servicio** (`signer_id`/`*_identity` de servicio, §1.3) |
| R-2 Custodia coherente | **Se resuelve** aquí (§2) |
| R-3 Registro/ancla vigentes, R-4 Pinning, R-7 Formato | **Se conservan**; sus actos son PA-3, PA-4, PA-5 (§6) |
| R-5 Procesos vivos «sin definir» | **Se define** (§3): dos programas `oneshot`, sin daemon ni puerto de escucha |
| R-6 Evidencia en sandbox | Se conserva (PA-6) |
| §3 «roles de firma humanos fuera de línea» | **Descartado**; se conserva como registro histórico |
| §4 fila 1 «modelo offline frente a servicio» | **Decidida**: servicio. Pasa a ser un registro de ratificación (PA-1) |
| §4 fila 7 «solo si se elige servicio» | **Se activa** (PA-7) |

Lo que **no** cambia: el propietario sigue siendo la raíz de confianza; las
firmas de servicio son **condiciones necesarias, no suficientes**, y nunca
autorizan una mutación (`docs/c8-single-owner-contract-proposal.md` CL-5.2); toda
acta lleva la declaración CL-6 literal.

## 1. Qué es un servicio determinista independiente (SDI)

### 1.1 Definición operativa

Un SDI es un programa **fijado por SHA** que, ante una solicitud mínima
(`correlation_id` y los pines esperados), **recalcula** desde fuentes que el
ejecutor no controla los hechos que atestigua, compara y, **solo si coinciden**,
firma. Aplica CI-1…CI-7 de `docs/c8-single-owner-contract-proposal.md` CL-1.1:

| Criterio | Cómo se cumple aquí |
|---|---|
| CI-1 identidad y clave propias | Una clave Ed25519 por servicio (`verifier-attestation`, `observer-attestation`), `key_id` y huella distintos entre sí y de `owner-authorization` y `host-identity` (E1–E3) |
| CI-2 custodia en medio distinto | Directorio de custodia **por servicio**, usuario de SO **por servicio**, **fuera del host del ejecutor** (§2) |
| CI-3 recalcula desde fuentes ajenas | Lecturas de solo lectura por identidad de lectura propia (S3 con versiones, CloudTrail, lectura saneada del host); nunca desde la salida del ejecutor |
| CI-4 programa por SHA | Paquete versionado; cambiar programa, pines o política es un acto propio con enfriamiento |
| CI-5 fallo cerrado | Sin coincidencia, sin salida firmada; el servicio escribe un registro de rechazo sin firma |
| CI-6 registro y testigo | Entradas, resultado y hash de la salida se anexan al expediente; ancla en Git conforme a CL-3 |
| CI-7 el actor no fuerza la firma | El invocador solo aporta `correlation_id`; el resultado depende únicamente de las fuentes |

### 1.2 Qué firma cada servicio (campos exactos del código)

De `infra/host-agent/host_agent_ed25519.py` (`PAYLOAD_FIELDS`, líneas 298-319 y
validación 360-389):

| Servicio | Propósito | Campos firmados | Restricciones del código |
|---|---|---|---|
| verifier | `verifier-attestation` | `correlation_id`, `evidence_sha256`, `interval_start`, `interval_end`, `results` (`{nombre: PASS|FAIL}`), `verifier_identity`, `execution_authorized` | `execution_authorized` debe ser `false` (`attestation-cannot-authorize-execution`); `results` no vacío |
| observer | `observer-attestation` | `correlation_id`, `operation_id`, `receipt_sha256`, `evidence_sha256`, `observed_at`, `observer_identity`, `execution_authorized` | ídem; `observed_at` posterior al fin del install y a la observación (`release_pull_closeout.verify_evidence_attestation`, líneas 582-606) |

**Determinismo, sin ambigüedad.** El *contenido* (`results`, `evidence_sha256`,
`receipt_sha256`) es función pura de las fuentes y del SHA del programa; la
misma entrada produce los mismos bytes de carga. Solo `signed_at` y `sequence`
dependen de reloj y estado; ambos se autentican en el mensaje firmado
(`signing_message`) y el `sequence` sale de un contador duradero por servicio
(`watermark`; `sequence-replay` si no crece). Ningún campo lo elige el invocador.

### 1.3 Identidades de servicio

`verifier_identity = svc-bakata-verifier-1`, `observer_identity = svc-bakata-observer-1`
(sin `:`: el token de identidad del código es `[A-Za-z0-9._-]{1,64}`)
(valores propuestos; fijarlos en PA-1). `check_observer_independence` compara
los tres tokens (`owner_identity` ≠ `verifier_identity` ≠ `observer_identity`) y
la clave: con servicios, la independencia es **de proceso y de clave, no de
administrador** (§7, R-A).

## 2. Separación efectiva de custodia respecto del ejecutor (resuelve R-2)

### 2.1 Hallazgo que se resuelve

Las claves cifradas de `verifier-attestation` y `observer-attestation` están en
`/etc/bakata-sbx/custody/<identidad>/private-key.enc` (root, 0600, desde
2026-12-18T22:03Z) **en el mismo host** donde corre el ejecutor
(`ip-172-26-6-183`). Root de ese host puede copiarlas, y un servicio que firme
desde ese host **no** es independiente del ejecutor. Ese host solo puede conservar
`host-identity` (D-E4) y material **público**.

### 2.2 Requisitos de custodia efectiva (SC-1…SC-7)

| ID | Requisito | Cómo se comprueba |
|---|---|---|
| SC-1 | Clave privada, passphrase y proceso de cada SDI **no** residen en el host del ejecutor, ni en su disco, snapshots, backups, journal o entorno | Inventario del host del ejecutor sin ficheros de custodia de verifier/observer (con hash previo); `ps`/`systemctl` sin esos procesos (hoy ya sin procesos: E6) |
| SC-2 | El ejecutor **no** puede invocar ni alimentar al SDI: no hay canal de entrada desde el sandbox; el SDI **tira** (pull) de fuentes y no escucha | Firewall del host atestador sin entrada desde el sandbox; ninguna unidad `.socket` |
| SC-3 | Una clave, un usuario de SO, un directorio 0700 y una passphrase **por servicio**, distintos | `stat`, `id`; ceremonia (`--custody-dir` por propósito) |
| SC-4 | Identidades de lectura **de solo lectura y distintas** por servicio; ninguna con permiso sobre recursos PROD | Readback IAM + `simulate-principal-policy` (solo lectura) |
| SC-5 | Acceso de login al host atestador solo del propietario (origen /32); ni el ejecutor ni el sandbox | Readback de la regla de firewall del proveedor |
| SC-6 | Las `private-key.enc` de generación 1 se **retiran** del host del ejecutor con copia de hash; esas claves se tratan como **expuestas** (cifrado, pero con copia posible en un host no independiente) | Listado de custodia del host del ejecutor sin ellas; entrada de revocación en el registro |
| SC-7 | Ninguna firma manual con esas claves (CL-2.2): una firma fuera del programa es un incidente | Registro de salidas del servicio = únicas firmas |

### 2.3 Dónde corre la custodia (opciones y recomendación)

| Opción | Descripción | Evaluación |
|---|---|---|
| **C1 (recomendada, mínima)** | **Un host atestador dedicado** (instancia pequeña, misma cuenta, fuera del sandbox), con dos usuarios de SO (`bakata-verifier`, `bakata-observer`), una custodia por usuario, unidades `oneshot` y acceso de login solo del propietario | Cumple SC-1…SC-7. Verifier y observer **comparten administrador del host** (root atestador = propietario): se declara (§7, R-A). Coste estimado, **no verificado**: del orden de USD 0,007/h para el plan nano (cifra del expediente `c8-pending-authorizations-dossier.md` §6) |
| C2 | Dos hosts, uno por servicio | Mejora la separación entre verifier y observer; duplica provisión y coste; **opcional**, no necesario para resolver R-2 |
| C3 | Servicios en la estación del operador | **Descartada**: comparte principal con el implementador y con la identidad de administración; disponibilidad y custodia en Windows sin definir |
| C4 | Ejecución en CI (GitHub Actions) con secreto de entorno | **Descartada** para esta ventana: exige OIDC/roles nuevos y viola CL-2.5 sin ventaja en tiempo |
| C5 | KMS | **Fuera de contrato** (DS-3 «No adoptar KMS»); la compatibilidad Ed25519 de KMS no se verificó aquí |

### 2.4 Claves: reutilizar o regenerar (decisión K)

| | K1 reutilizar generación 1 (mover los `.enc`) | **K2 regenerar generación 2 en el host atestador (recomendada)** |
|---|---|---|
| Independencia | Débil: los `.enc` residieron en el host del ejecutor (SC-6) | Cumple CI-2: la clave **nace y permanece** en el host atestador |
| Pasos | Mover ficheros, aportar passphrases al servicio | Ceremonia en el atestador (`scripts/offline_key_ceremony.py`, `--custody-dir`), registro nuevo, **ancla nueva y época avanzada** (`scripts/offline_registry_sign.py --previous`, `--retire-superseded`), pines nuevos |
| Coste de tiempo | Menor | Una firma offline del propietario (la misma que renueva el ancla, R-3) |
| Uso admisible | Solo como **ensayo**; sus firmas no cuentan como independientes | Cuenta como independiente |

La firma offline del propietario no se evita en ninguna variante: el registro
ya requiere trust y ancla vigentes (R-3; hoy no hay documento de trust en el
host). K2 solo añade que la misma sesión firme la generación 2.

### 2.5 Enmienda mínima de contrato que implica esta solución

`docs/host-agent-ed25519-custody.md` §3 paso 1 exige generar «nunca en el host,
CI, S3 ni Git», y `c8-single-owner-contract-proposal.md` CL-2.5 deja las claves
de servicio **en línea** fuera del contrato y bajo enmienda separada. Un SDI
desatendido necesita su clave en línea, **en un host distinto del ejecutor**. Por
tanto PA-1 debe ratificar, como texto exacto: «las claves de verifier y observer
pueden residir en un host atestador distinto del host del ejecutor, usadas solo
por su programa (CL-2.2)». Esto **sustituye** la recomendación DS-3 «medio
separado offline» y es la única modificación de contrato que este diseño
requiere. **No altera** C8-AMD-1, A-12 ni los criterios A12-1…A12-8.

## 3. Arquitectura mínima y procesos vivos (resuelve R-5)

```
Propietario (SSH /32) ──ssh──▶ host atestador (fuera del sandbox)
                                 │  systemctl start bakata-attest-verifier@<CID>   (oneshot)
                                 │  systemctl start bakata-attest-observer@<CID>   (oneshot)
                                 ├─ lee (solo lectura): S3 sandbox con versiones, CloudTrail, trail S3
                                 ├─ observer: lectura saneada del host por usuario sin privilegios
                                 └─ escribe: outbox/<CID>.json (acto firmado) o rechazo sin firma
Control (estación del operador) ──scp──▶ outbox  → pines → verificación  (sin entrada desde el sandbox)
```

- **Procesos vivos:** ninguno permanente. Dos unidades `oneshot` plantilla
  (`%i = correlation_id`), sin `.socket`, sin puerto y sin entrada de red.
  El arranque lo hace el propietario o la automatización del acto, no el ejecutor.
- **Identidades de lectura** (decisión D-P10-1, a ratificar en PA-7):
  recomendada una identidad IAM de solo lectura **por servicio** con política
  mínima y `Deny` explícito sobre recursos PROD (acto IAM = M-3). Alternativa
  Roles Anywhere: exige PKI y ceremonia adicionales; mayor tiempo. El tipo de
  credencial no se verificó contra la cuenta.
- **`cloudtrail:LookupEvents` no admite restricción por recurso:** el verifier
  leerá eventos de gestión de toda la cuenta (solo lectura). Se acepta y se
  declara (R-B, §7).
- **Observer:** lectura del host por un usuario sin privilegios con comando
  fijo de solo lectura (`readlink -e /srv/bakata/current`, `systemctl is-active`,
  digest del journal saneado). Crear ese usuario es una mutación del sandbox
  (parte de PA-7b).
- **Estado:** `watermark` por servicio, escrito solo por su usuario; falla
  cerrado si falta o retrocede.
- **Código:** **no existe** en el checkout (R-5; búsqueda de `.sign(` solo
  mostró ceremonia, registro y pruebas). Hay que escribirlo (M-4): PR normal con
  vectores positivos y negativos fijos y Full CI del SHA exacto. Es el
  elemento de mayor duración del plan (ver `docs/a12-4-readiness-and-t0.md` §5).

### 3.1 Matriz de fallo cerrado

| Condición | Resultado |
|---|---|
| Fuente inalcanzable o paginación incompleta | Sin firma; rechazo registrado |
| `results` con INCIERTO | Sin firma; el juicio es del propietario (CL-1.4) |
| Digest de entrada ≠ recalculado | Sin firma |
| `watermark` ausente o `sequence` no creciente | Sin firma |
| Clave o registro no vigentes / revocados / ancla caducada | Sin firma |
| Programa con SHA ≠ pin | Sin ejecución |
| Observador = misma clave que verifier/owner/host-identity | `observer-not-independent`; sin firma |

## 4. Estado actual contra los requisitos (lectura 11:22–11:44Z)

| Requisito | Estado | Evidencia |
|---|---|---|
| 4 claves distintas, registro = paquete público | Cumplido (público) | E1–E3 del documento P-10 |
| Sin procesos verifier/observer | Cumplido (hoy no hay nada) | lectura SSH 2026-12-19T11:38Z: `ps` y `systemctl list-units --all` sin coincidencias |
| `.enc` de verifier/observer **fuera** del host del ejecutor | **No cumplido** | E5 |
| Host atestador, usuarios, identidades de lectura | **No existen** | — |
| Programas verifier/observer | **No existen** | R-5 |
| Trust, ancla vigente, pines en Control | **Pendientes** | R-3, R-4 |

## 5. Condiciones STOP de la activación

1. Cualquier clave privada, passphrase o `.enc` en Git, chat o diff.
2. Un SDI instalado en el host del ejecutor o alcanzable por el ejecutor (SC-1/SC-2).
3. Observer o verifier con la misma clave o `*_identity` que owner u otro servicio.
4. `pinned_keys` derivado de la copia del host en lugar del paquete de la ceremonia.
5. Ancla vencida según la política vigente (24 h, `host-agent-pull-dependency-matrix.md` C6) en el momento del claim.
6. Uso de SSM/SSO/credenciales de administración dentro de `[T_MASK, T_CLOSE]`.
7. Firma manual con claves de servicio (CL-2.2).
8. Cambio de programa/SHA, pines o custodia sin repetir el ensayo (CL-7.3).

## 6. Las ocho autorizaciones pendientes: agrupadas y justificadas

Son las ocho filas de `p10-verifier-observer-requirements.md` §4, **reformuladas
para el modelo de servicios** y agrupadas por naturaleza. **Ratificar diseño no
crea ni cambia nada; cada mutación necesita su registro propio** (SHA, intervalo
UTC, alcance, rollback; `broker-unit-and-a12-window.md` §4). Aprobarlas en una
misma entrega **no las fusiona** (`c8-single-owner-contract-proposal.md` §5.4).
Ninguna está concedida. Los IDs `PA-*` son nombres de trabajo de este documento;
la correspondencia con `M-1…M-8` de `c8-single-owner-contract-proposal.md` §6
figura en la columna final.

### Grupo G1 — Ratificación de diseño (no muta nada)

| ID | Qué se ratifica | Por qué es necesaria | Si falta | M-n |
|---|---|---|---|---|
| **PA-1** *(fila 1)* | Modelo de servicios deterministas independientes + host atestador; texto de §2.5 (enmienda de custodia/CL-2.5) en sustitución de DS-3 «medio offline»; identidades `svc-*` (§1.3); decisiones K (K2) y D-P10-1 | La decisión ya está tomada, pero DS-3 recomendaba medio offline y CL-2.5 exige enmienda separada para claves en línea. Sin registro escrito, el diseño contradice el contrato vigente | STOP: no se puede crear ninguna clave ni host (PA-2, PA-7b) | M-6 (texto), RG-2 |
| **PA-7a** *(fila 7, parte diseño)* | Este diseño revisado, la especificación de unidades/usuarios/identidades de lectura y el dictamen de **P-10 homónimo** (revisión independiente del SHA y del diff de IAM/bucket), en su forma de revisión mecánica independiente con CL-6 | Un servicio sin revisión independiente del programa y de su IAM repite RT-6 (sesgo de autorrevisión) sin mitigación | STOP de PA-7b | M-4 (revisión) |
| **PA-8** *(fila 8)* | Declaración de **no traslado a PROD**: todo lo aquí descrito es solo sandbox (DS-7); PROD exige acto separado, nuevo SHA, nueva ventana y readback | Evita que un GO de sandbox se lea como GO de PROD | Riesgo de alcance, no bloquea el sandbox | M-8 |

### Grupo G2 — Custodia e identidades (mutaciones reales, en orden)

| ID | Mutación | Por qué es necesaria | Reversión | Duración est. |
|---|---|---|---|---|
| **PA-7b** *(fila 7, parte acto)* | Crear el host atestador (instancia pequeña, firewall solo propietario /32); usuarios, directorios, unidades `oneshot`; instalar el paquete verificado por SHA; crear las identidades de lectura por servicio (IAM) y el usuario de observación sin privilegios en el sandbox. **Excluye** claves, registro y pines | Sin un host distinto del ejecutor no hay custodia efectiva (R-2) | Destruir host y usuarios; borrar identidades IAM; borrar el usuario de observación | 45–90 min (**estimación**, con el programa ya escrito y revisado) |
| **PA-2** *(fila 2)* | **K2:** generar generación 2 de verifier y observer **en el host atestador**; **retirar** del host del ejecutor las `private-key.enc` de generación 1 con copia de hash, y revocarlas en el registro. No se entregan a custodios humanos. No se borra estado de ejecución | Cierra SC-1/SC-6: ninguna clave que haya residido en el host del ejecutor cuenta como independiente | Registro nuevo con época avanzada; no se restaura un registro anterior | 20–30 min |

### Grupo G3 — Confianza: registro, ancla y pines (mutaciones, con firma offline del propietario)

| ID | Mutación | Por qué es necesaria | Reversión | Duración est. |
|---|---|---|---|---|
| **PA-5** *(fila 5)* | **Firma offline del propietario:** registro con generación 2, ancla encadenada, época avanzada; renovación del ancla si va a vencer (política de 24 h; hoy `anchored_at` 2026-12-18T21:51:40Z ⇒ vence ≈ 2026-12-19T21:51Z) | Es la única acción que solo el propietario puede hacer; condiciona PA-3 y PA-4 | Nuevo registro con época mayor; la revocación no revoca sesiones AWS vivas | 15–20 min de la persona |
| **PA-3** *(fila 3)* | Instalar en `/etc/bakata-sbx` registro, ancla, floor y **trust** (hoy **no hay trust**), con SHA, ventana UTC y rollback; ejecutar `verify_anchor` antes de cada claim | Sin trust, el ejecutor falla cerrado (`RegistryUnavailable`); sin él no hay claim | Reinstalar el set anterior **no** es posible (floor/época): se publica uno nuevo | 10–15 min |
| **PA-4** *(fila 4)* | Entregar a Control `pinned_keys` (owner, verifier, observer + lista de exclusión `host-identity`) **derivados del paquete de la ceremonia**, custodiados fuera del host y del dossier | R-4: hoy no existe ningún pin real para comparar con el registro del host | Retirar pines y registrar | 10 min |

### Grupo G4 — Prueba (sandbox, sin efecto externo)

| ID | Qué se hace | Por qué | Reversión |
|---|---|---|---|
| **PA-6** *(fila 6)* | Prueba en sandbox con pines reales: un reclamo válido y cinco negativos (registro antiguo, ancla caducada, clave revocada, propósito cruzado, secuencia repetida) más `registry_matches_pins` con las cuatro mutaciones de §6 del documento P-10 | R-6: demuestra que registro, pines y servicios funcionan juntos | Sin estado persistente nuevo salvo el watermark (que no se borra) |

### Orden y dependencias

`PA-1 → PA-7a → PA-8` (mismo acto de ratificación) → `PA-7b → PA-2 → PA-5 → PA-3 → PA-4 → PA-6`.
Las firmas del propietario que **no** dependen de un SHA de programa aún
inexistente pueden firmarse en la **primera** entrega; las ligadas a SHA exacto
(PA-7b, PA-2, PA-3) se confirman con el sello de SHA de la **segunda** entrega
(`docs/a12-final-signature-dossier.md` §1). No hay forma de firmar un SHA que
aún no existe sin romper la regla «insumo exacto».

## 7. Riesgos residuales declarados (aceptación del propietario)

| ID | Residual | Naturaleza |
|---|---|---|
| R-A | Verifier y observer **comparten administrador** del host atestador (C1): la independencia es de proceso y de clave, no de administrador | Declarado en CL-6; se reduce con C2 si se decide |
| R-B | `cloudtrail:LookupEvents` lee eventos de gestión de toda la cuenta (solo lectura, sin recurso restringible) | Aceptado; sin escritura |
| R-C | Identidades de lectura de larga duración (si D-P10-1 = usuario IAM) | Rotación a cargo del propietario; sin permisos de escritura |
| R-D | Disponibilidad del host atestador: si cae, no hay firma ⇒ fallo cerrado (sin ventana), no fallo abierto | Aceptado |
| R-E | Código del SDI escrito e integrado por la misma automatización (RT-6): se mitiga con vectores fijos, SHA y revisión mecánica independiente (PA-7a) | Declarado |

Toda acta que use estos servicios lleva literalmente: «**Independencia de
proceso y de clave. Sin revisión humana independiente. El propietario es la raíz
de confianza y asume la responsabilidad. Suplente humano: no designado.**»
(CL-6.)

## 8. Qué NO hace este documento

No ratifica nada (ni PA-1…PA-8, ni C8-AMD-1, ni RG-1…RG-3); no crea claves,
hosts, usuarios, roles, unidades, pines, anclas ni registros; no escribe
código del servicio; no toca AWS ni el sandbox; no declara C8, A-12, el broker
ni el canal pull acreditados; no sustituye el Full CI del SHA exacto ni el
dictamen de P-10 homónimo.

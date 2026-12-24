# Expediente de firmas definitivo — C8-AMD-1, P-14 y ACT-A12-4

**Estado al 2026-12-19 (≈12:00Z): expediente para firma del propietario. Ninguna
casilla está marcada. Este documento no firma, no autoriza y no ejecuta nada.**
No declara C8, A-12, el broker ni el canal pull acreditados. Sin BAB/BBR.

Objetivo: reunir **todas** las firmas pendientes en una sola entrega para
minimizar interrupciones, sin fundir actos: cada registro conserva su límite
propio (SHA, intervalo UTC, alcance, rollback); una firma en la misma hoja **no**
aprueba otro registro, y un silencio no aprueba
(`docs/c8-pending-authorizations-dossier.md` §8; `broker-unit-and-a12-window.md` §4).
Una autorización general («hacer todo») no es válida. Ningún GO de sandbox se
traslada a PROD.

## 0. Cómo leer los nombres

| ID | Qué es | Dónde está definido |
|---|---|---|
| `C8-AMD-1` | Enmienda de propietario único (suplente diferido, gate GA-1…GA-11, riesgo R-1…R-9) | `docs/c8-amendment-single-owner.md` §3 |
| `ACT-A12-4` | Acto de la **ventana A-12 de sandbox** (etapa A12-4). Es el nombre de trabajo que agrupa `ACT-C8`, `ACT-A12-MASK-SBX` y `ACT-A12-OBSERVE` (y, solo si el propietario lo marca, `-DEPLOY/-ROLLBACK/-CLOSEOUT`) | `c8-pending-authorizations-dossier.md` §5; §4 de este documento |
| `P-14` | **No consta definido en `docs/` del checkout** (búsqueda en todo el repositorio sin coincidencias). Se recibió como nombre de una firma pendiente | §3 (campos a completar por quien lo definió) |
| `PA-1…PA-8` | Las ocho autorizaciones de P-10 (servicios deterministas independientes) | `docs/p10-independent-services-design.md` §6 |

## 1. Plan de entrega: una hoja, dos momentos (mínimo irreducible)

La regla «SHA y digest del insumo **exacto**» impide firmar hoy lo que depende
de un SHA que aún no existe (programa de los servicios, posible corrección de
H-1). Por eso el expediente se entrega **una vez**, con dos momentos de firma;
el segundo es una confirmación corta de sellos, no un documento nuevo:

| Momento | Cuándo | Qué firma el propietario | Duración |
|---|---|---|---|
| **Firma 1** (con la entrega) | Ahora | §2 C8-AMD-1 (registro + Anexo A), §3 P-14, §5 `PA-1`, `PA-7a`, `PA-8` (ratificación de diseño), §4.1 parámetros de ACT-A12-4 que **no** dependen de SHA (alcance, nodo, bucket, rollback, RTO, GA-9), §4.4 `ACT-SBX-EXTEND` si procede | 20–30 min |
| **Firma 2** («sello de SHA») | Cuando haya Full CI verde del SHA exacto y el dictamen de P-10 homónimo | Sello de SHA y digests en `PA-7b`, `PA-2`, `PA-3`, `PA-4`, `PA-6` y en `ACT-A12-4`; **firma offline del registro/ancla** (`PA-5`, clave de propietario, fuera del sandbox) | 15–25 min |

No hay un diseño con **menos de dos** momentos que respete la regla del SHA
exacto: pre-firmar «el SHA que salga verde» es una autorización en blanco y
queda **descartada**. Todo lo demás (preparar paquetes, ejecutar, recoger
evidencia) lo hace la automatización sin interrumpir al propietario.

## 2. Firma 1 — C8-AMD-1 (ratificada; falta adjuntar el registro firmado)

**Estado reportado:** ratificada por decisión del propietario comunicada en el
encargo del 2026-12-19. **El registro firmado no consta en el checkout**
(`c8-installed-evidence-and-bc-status.md` línea 62 y `c8-pending-authorizations-dossier.md`
línea 118 la dan por no ratificada a 2026-12-18). Este expediente **conserva** la
ratificación y ofrece el registro que debe adjuntarse; no la sustituye ni la
reescribe.

| Campo | Valor |
|---|---|
| ID / versión | `C8-AMD-1` / ⟨v⟩ |
| Ratificada (UTC) / por | ⟨fecha-hora⟩ / ⟨propietario⟩ |
| SHA base / SHA de la enmienda | ⟨…⟩ / ⟨…⟩ (commit docs-only de `c8-amendment-single-owner.md` §3 con Full CI del SHA) |
| Vigencia | ⟨N⟩ días (propuesta 90); caduca sola; revocable |
| Ámbito | **Solo sandbox**; no cubre PROD ni enmascarado permanente de SSM |
| Titular | Ardi (titular = propietario: declarado) |
| Suplente humano | **No designado; no se da por cumplido** (`c8-amendment-single-owner.md` Anexo A, punto 1) |
| Aceptación de riesgo R-1…R-9 (Anexo A) | ☐ firmada, versión ⟨v⟩, caducidad ⟨fecha⟩ |
| Gates GA-1…GA-11 | Siguen **vigentes**: C8-AMD-1 difiere el suplente, no exime del ensayo (`ACT-C8`, §4) |

Declaración literal en toda acta (CL-6): «**Independencia de proceso y de clave.
Sin revisión humana independiente. El propietario es la raíz de confianza y asume
la responsabilidad. Suplente humano: no designado.**»

## 3. Firma 1 — P-14 (campos a completar; no definido en `docs/`)

`P-14` **no figura** en ningún documento del checkout y no se infiere aquí:
inventar su alcance equivaldría a fabricar una autorización. Se reserva el
registro para que se firme en la misma hoja, **una vez completado** por quien
lo definió.

| Campo | Valor |
|---|---|
| ID | `P-14` |
| Qué es / quién lo definió | ⟨a completar⟩ / ⟨a completar⟩ |
| Naturaleza | ☐ ratificación de diseño  ☐ mutación real (si es mutación, exige los campos de §6) |
| Depende de / bloquea | ⟨…⟩ |
| Decisión | ☐ Autorizo ☐ No autorizo ☐ Con cambios: |

Si en el momento de firmar `P-14` sigue sin definición escrita, se deja
**sin firmar** y no bloquea las demás firmas.

## 4. Firma 1 y 2 — ACT-A12-4 (ventana A-12 de sandbox)

### 4.1 Parámetros del acto

| Campo | Valor |
|---|---|
| Cuenta / región | `765761474007` / `us-east-1` |
| Host / entorno | `bakata-sbx-c8-sandbox` (`ip-172-26-6-183`), **sandbox**; caduca **2026-12-19T19:41Z** |
| Nodo SSM del sandbox | `mi-07ab148bcec2eab4d` (`bakata-sbx-c8-ssm`); excluido: `mi-00a0a0f9c8820db5c` (PROD) |
| Bucket / trail | `bakata-sbx-c8-sandbox` / `bakata-sbx-c8-ssm-trail` |
| Paquete instalado hoy | `source_commit 094e1ac2e9e3df97ff5218500fbe063435289a2c`, manifiesto `934a2e6f…cc61`. **⟨SHA final, sellado en la Firma 2⟩** si H-1 se corrige |
| Colector A-12 | `3ad63a1c` (revisado) / ⟨SHA final⟩ |
| Intervalo UTC (`T0`…`T_RESTORE`) | **⟨T0⟩** …: ver §4.3. Cota de `T0` para alcance completo: **no hay** válida hoy |
| Ejecuta / verifica / firma | automatización / servicios P-10 (si el alcance los usa) / propietario (CL-5.4) |
| Rollback | `.path`, poller, ejecutor, stage, install parados; `unmask` + `start` de SSM; reposición de credenciales; revocación de credenciales gestionadas; estado local **no** se borra |
| Criterios | Filas A12-1…A12-8 del §2.6 sin cambios; filas E-* solo si se marca ese alcance |

### 4.2 Sub-actos (cada uno es un límite propio; misma hoja, casillas separadas)

| Sub-acto | Alcance | Excluye | ☐ Autorizo |
|---|---|---|---|
| `ACT-C8` | Ensayo GA-1…GA-11 de C8-AMD-1: regla /32, clave, SSH, consola, bloqueo y restauración, recuperación con SSM enmascarado, acta | Declarar C8 acreditado sin acta | ☐ |
| `ACT-A12-MASK-SBX` | Parar y enmascarar `amazon-ssm-agent` **solo en el sandbox** entre `T_MASK` y `T_CLOSE` | PROD | ☐ |
| `ACT-A12-OBSERVE` | Una `observe/host-health` aprobada, `.path`, poller, ejecutor, segunda pasada, CloudTrail `[T_MASK, T_CLOSE]` | install, rollback, closeout | ☐ |
| `ACT-A12-DEPLOY` / `-ROLLBACK` / `-CLOSEOUT` | Ver `c8-pending-authorizations-dossier.md` §5 | PROD | ☐ ☐ ☐ — **No viable hoy:** BC-1 (entrypoint de install), BC-2 (`recover()`), BC-3 (closeout) abiertos |

### 4.3 Condiciones que deben cumplirse antes de ejecutar (`T_PRE`)

1. Declaración de disponibilidad del propietario (GA-9), firmada **antes de
   `T_MASK`**: ☐ firmada (⟨UTC⟩).
2. RTO 60 min ratificado por escrito: ☐.
3. Alcance CloudTrail aprobado y fichero `bakata-a12-scope-v1` sellado: ☐.
4. Dictamen P-10 homónimo y Full CI del SHA exacto: ☐ ⟨ref⟩.
5. Puertas previas del broker: N2/N4 (lecturas), N5/N6 (negativos), IV-5 repetida
   justo antes de `T_MASK`, A-5 fuera de la ventana (`a12-4-readiness-and-t0.md` §2, §3).
6. Slot inicial `idle`/`suspended` (P-9) y decisión de H-1 (`a12-4-readiness-and-t0.md` §5.1): ☐.
7. Instrumento retenido (`ACT-L4-RETAIN`, no definido en `docs/`): su limpieza
   efectiva sigue pendiente y es independiente de esta firma.

### 4.4 `ACT-SBX-EXTEND` (si T0 o el cierre pasarían de 19:41Z)

Cota de `T0` para alcance **observe** ≈ 16:40Z; para alcance completo hoy no hay
cota válida (`a12-4-readiness-and-t0.md` §5.3). Alcance: mover **solo** la
caducidad del sandbox al instante UTC ⟨…⟩ (mecanismo no está en el repositorio:
lo indica el operador). Coste estimado, **no verificado**: ≈ USD 0,17 por 24 h.
Condición previa: exportar la evidencia a destino durable. ☐ Autorizo ☐ No.

### 4.5 Opción de alcance (decisión de la Firma 1)

☐ **O-1** completa (diferida: requiere BC-1…BC-3)  ☐ **O-2** solo observe
(acreditación **solo de observe**, §2.10 de `broker-unit…`)  ☐ no abrir hoy.
Con `T0` objetivo ⟨…⟩ UTC.

## 5. Firma 1 y 2 — las ocho autorizaciones de P-10

Detalle, justificación, dependencias y reversión en
`docs/p10-independent-services-design.md` §6. Cada una es un **registro propio**.
La columna «Momento» indica cuándo se firma; «Tipo» distingue ratificación de
diseño (no muta nada) de mutación real.

| ID | Tipo | Momento | ☐ Autorizo | ☐ No | Con cambios |
|---|---|---|---|---|---|
| `PA-1` Modelo de servicios + host atestador + enmienda CL-2.5 / custodia §3 paso 1; decisiones K (K2) y D-P10-1 | **Ratificación de diseño** | Firma 1 | ☐ | ☐ | |
| `PA-7a` Diseño revisado y dictamen P-10 homónimo (revisión mecánica independiente, CL-6) | **Ratificación / verificación** | Firma 1 (diseño) y Firma 2 (dictamen del SHA) | ☐ | ☐ | |
| `PA-8` No traslado a PROD; solo sandbox | **Ratificación de diseño** | Firma 1 | ☐ | ☐ | |
| `PA-7b` Host atestador, usuarios, unidades `oneshot`, identidades de lectura, usuario de observación | **Mutación real** (AWS/host) | Firma 2 (sello de SHA y digest) | ☐ | ☐ | |
| `PA-2` K2: generar gen. 2 en el atestador; retirar `private-key.enc` gen. 1 del host del ejecutor con hash; revocar | **Mutación real** (custodia) | Firma 2 | ☐ | ☐ | |
| `PA-5` Firma offline: registro gen. 2, ancla encadenada, época avanzada; renovación (vence ≈ 2026-12-19T21:51Z) | **Mutación real** (firma del propietario) | Firma 2 | ☐ | ☐ | |
| `PA-3` Instalar registro, ancla, floor y **trust** (hoy no hay trust) en el host | **Mutación real** (host) | Firma 2 | ☐ | ☐ | |
| `PA-4` Entregar `pinned_keys` a Control desde el paquete de la ceremonia | **Mutación real** (Control) | Firma 2 | ☐ | ☐ | |
| `PA-6` Prueba en sandbox con pines reales (1 positivo + 5 negativos) | **Mutación real** (prueba) | Firma 2 | ☐ | ☐ | |

Son **ocho autorizaciones** (`PA-1…PA-8`); `PA-7` se firma en dos registros (7a
diseño, 7b mutación) y `PA-8` es una declaración de no solicitud.

Si se elige `O-2` (solo observe), `PA-7a/7b`, `PA-2`, `PA-4` y `PA-6` **no son
necesarias para la ventana**: los servicios verifier/observer firman rollback y
closeout, que `ACT-A12-OBSERVE` excluye. Siguen necesarias `PA-3` y `PA-5` (el
ejecutor exige trust y ancla vigentes antes de cada claim).

## 6. Registro de decisión (uno por acto; plantilla)

| Campo | Valor |
|---|---|
| ID de acto | |
| Autoriza / ejecuta / verifica | |
| Cuenta, región, host, entorno | |
| SHA y digest del insumo exacto | |
| Intervalo UTC (caduca al final) | |
| Rollback autorizado | |
| Declaración CL-6 incluida | ☐ |
| Decisión | ☐ Autorizo ☐ No autorizo ☐ Con cambios: |
| Firma / huella | |
| Fecha-hora UTC | |

## 7. Qué NO hace este expediente

No firma por el propietario ni simula una firma; no ratifica `C8-AMD-1` (la da
por ratificada por decisión comunicada y pide adjuntar el registro); no define
`P-14`; no autoriza AWS, SSM, instancias ni PROD; no crea recursos, claves,
anclas ni pines; no declara C8 ni A-12 acreditados; no sustituye el Full CI del
SHA exacto; no simula un suplente humano.

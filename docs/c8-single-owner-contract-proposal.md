# Propuesta contractual para operación con propietario único (C8)

**Estado al 2026-12-18: PROPUESTA PARA RATIFICACIÓN. No ratificada. C8 sigue en
NO-GO.** Este documento **no ratifica `C8-AMD-1`, no declara C8 cumplido, no
modifica ningún contrato, no autoriza ninguna mutación real y no ejecuta nada**
(sin AWS/SSM/Docker/red, sin BAB/BBR). Línea base: commit `9da1aefb`.

Premisa del operador: **Ardi y el propietario son la misma persona**; empresa de
propietario único, sin personal ni infraestructura adicional. No existe ni se
simula un suplente humano.

Parte de `docs/independence-single-owner-analysis.md` (en adelante **ANÁLISIS**:
criterios CI-1…CI-7, gates G-1…G-6, riesgos RT-1…RT-8, decisiones DS-1…DS-7) y de
`docs/c8-amendment-single-owner.md` (**ENMIENDA**: `C8-AMD-1`, GA-1…GA-11,
R-1…R-9). Ninguno queda ratificado por este documento.

## 0. Resumen y determinaciones

1. **Qué se propone:** un conjunto contractual de ocho cláusulas (§2) que
   sustituye «persona distinta» por **control independiente verificable**
   donde un servicio puede dar esa garantía (G-1, G-2 y parte de G-3), declara
   lo que **no** puede dar, y deja la autorización final y la responsabilidad en
   el propietario.
2. **Matriz DS-1…DS-7 (§3)** con el texto exacto de cada decisión de `9da1aefb`,
   recomendación definitiva, justificación, coste recurrente e impacto operativo.
   Prioridad: **coste recurrente cero y mínima intervención manual**.
3. **Determinación sobre el arrendamiento autónomo de SSM (§4):
   COMPLEJIDAD EVITABLE** para propietario único con el alcance recomendado
   (enmascarado solo en sandbox, dentro de ventana). Se vuelve indispensable
   **solo** si el propietario decide enmascarar SSM de forma **permanente en
   PROD**; incluso entonces la alternativa de menor complejidad es **no
   enmascararlo**. **Esto revisa la recomendación de DS-5 de `9da1aefb`**
   («diseñar antes de cualquier enmascarado fuera de sandbox»): ver §3 y §4.5.
4. **Ratificación agrupada (§5):** tres grupos aprobables por separado, y una
   **separación estricta entre ratificar diseño y autorizar mutaciones reales**
   (§6): ninguna aprobación de este documento crea claves, pines, roles, commits
   de enmienda, ventanas ni enmascarados.
5. **Qué sigue en NO-GO tras ratificar todo** (§8): C8 no se acredita por
   ratificar; hacen falta ensayo, acta, RTO ratificado, las 8 decisiones del
   propietario, y las autorizaciones de mutación de §6.

## 1. Principios de la propuesta

| # | Principio | Origen |
|---|---|---|
| P-1 | Independencia **de proceso y de clave**, no de voluntad: se declara así en toda acta | ANÁLISIS §0.4, §6.8 |
| P-2 | Un servicio solo **veta**; nunca autoriza solo. Toda mutación sigue exigiendo la aprobación del propietario | §2, cláusula 5 |
| P-3 | Fallo cerrado ante cualquier discrepancia | CI-5 |
| P-4 | Coste recurrente cero y mínima intervención manual; sin infraestructura nueva | Instrucción del operador |
| P-5 | Lo que no se puede sustituir se **reconoce y se acepta por escrito**, no se oculta | RT-1…RT-8 |
| P-6 | Ratificar diseño ≠ autorizar mutaciones | §6 |
| P-7 | Cada texto vigente se enmienda por separado, con commit propio y Full CI del SHA | ANÁLISIS §5 |

## 2. Texto contractual propuesto

Redacción lista para adoptar. Los IDs (`CL-*`, `CI-*`) son nombres de trabajo.

### CL-1 Independencia técnica mediante servicios verificadores y observadores deterministas

> **CL-1.1** Se admite como aprobante independiente (en los gates donde el texto
> vigente dice «persona distinta», «dos personas» u «observador distinto del
> propietario») un **servicio de control independiente** que cumpla **todos** los
> criterios siguientes:
>
> - **CI-1** identidad y clave Ed25519 propias, con `signer_id` y huella distintos
>   de los del propietario y del otro servicio, fijadas en los pines de Control
>   **fuera del dossier**;
> - **CI-2** custodia de la clave en un medio distinto del de las demás claves,
>   sin copia en el host, en CI, en S3 ni en Git;
> - **CI-3** **recalcula** los hechos que atestigua desde fuentes que el actor no
>   controla en el acto (versiones de S3, recibos, sondas externas, CloudTrail),
>   nunca desde la salida del ejecutor;
> - **CI-4** programa **fijado por SHA** y versionado; el cambio del programa, de
>   sus pines o de su política es un acto propio, con enfriamiento y registro;
> - **CI-5** **fallo cerrado**: si el recálculo no coincide, no firma;
> - **CI-6** entradas y resultado registrados en el ledger y publicados en el
>   testigo externo (CL-3);
> - **CI-7** el actor no puede **forzar** la firma: el servicio firma solo si
>   recalcula.
>
> **CL-1.2** El servicio de control independiente **no** es una persona ni se
> trata como tal. Su aprobación acredita que un proceso determinista recalculó
> los hechos y coincidieron. No acredita juicio, ni responsabilidad personal.
>
> **CL-1.3** Dos servicios distintos: el **verificador** (rol `verifier`: valida
> digest, estado del recibo, latch, journal y solicitud sucesora) y el
> **observador** (rol `observer`: atestigua la evidencia posterior al install,
> con fuentes ajenas al adaptador y rol de solo lectura). No comparten clave,
> `signer_id` ni medio de custodia.
>
> **CL-1.4** Ningún servicio sustituye a la persona en: juicio sobre `INCIERTO`,
> aceptación de riesgo, disponibilidad, presencia, ni conflicto de intereses del
> titular (CL-4, CL-5).

### CL-2 Identidades criptográficas separadas y custodia documentada

> **CL-2.1** Existen exactamente tres identidades de aprobación:
>
> | Identidad | Rol en Control | Titular de la custodia | Medio de custodia |
> |---|---|---|---|
> | Propietario | `owner` | Propietario | Medio A (hardware u offline del propietario) |
> | Verificador | `verifier` | Propietario (custodio, no usuario libre) | Medio B, **distinto** de A |
> | Observador | `observer` | Propietario (custodio, no usuario libre) | Medio C, **distinto** de A y B |
>
> **CL-2.2** Las claves de verificador y observador se usan **solo a través de su
> programa** (CL-1.1 CI-4), no se firman manualmente. Una firma manual con esas
> claves es un incidente y se registra como tal.
>
> **CL-2.3** Se mantiene un **registro de custodia** (fuera de Git, sin material
> de clave) con, por identidad: `key_id`, huella SHA-256 de los 32 bytes públicos,
> vigencia, medio y lugar de custodia, fecha de generación, respaldo sellado (si
> existe), fecha de la última verificación de custodia y estado de revocación.
> La ceremonia sigue `docs/host-agent-ed25519-custody.md` §3 (generar en la
> estación offline del titular, nunca en host, CI, S3 ni Git; vinculación con los
> pines de Control; ancla firmada).
>
> **CL-2.4** Toda rotación o revocación avanza la época (custody §3 «Rotación,
> revocación y rollback»). Un restore de custodia a una época anterior se
> rechaza.
>
> **CL-2.5** Una clave de servicio **en línea** (en CI o en el host) queda **fuera
> de este contrato** y exige una enmienda separada de custody §3 paso 1.

### CL-3 Testigo externo mediante el Git existente

> **CL-3.1** Tras cada ancla firmada (custody §3 paso 6), se publica en el
> historial del repositorio Git existente la **cabeza de la cadena de anclas**:
> `ledger_seq`, `anchored_at`, `keys_sha256` y el SHA-256 de la cabeza
> (`prev_anchor_sha256` encadenado). **Solo hashes y números**: sin secretos, sin
> PII, sin identificadores de cliente.
>
> **CL-3.2** El testigo aporta **orden y detección de reescritura posterior**:
> quien reescriba el ledger o la cadena sin reescribir también el historial
> público queda en evidencia. **No impide** la reescritura y **no es** una marca
> temporal criptográfica: la fecha de un commit la fija el cliente; el orden lo da
> el grafo de commits.
>
> **CL-3.3** Mientras `main` conserve protección contra reescritura de historia y
> exista copia independiente (clones o forks de terceros, no garantizados), el
> testigo conserva valor. Si se desprotege `main`, se anota en el acta y el
> testigo pasa a **informativo**.
>
> **CL-3.4** No se crea infraestructura nueva: ni Rekor propio, ni servicio de
> sellado, ni bucket adicional. Rekor público y KMS son opciones **fuera** de este
> contrato (DS-3, DS-4).

### CL-4 Reconocimiento de la ausencia de suplente y de los riesgos RT-1…RT-8

> **CL-4.1** El propietario **reconoce** que **no existe suplente humano** y que
> este contrato **no cumple** el requisito de suplente de
> `host-pull-closeout-and-recovery.md` §5: lo **difiere** y lo sustituye, solo
> en el ámbito de CL-7, por el gate alternativo de `C8-AMD-1` (record separado).
>
> **CL-4.2** El propietario **reconoce y acepta** expresamente los riesgos
> residuales siguientes, que ningún servicio elimina:
>
> | ID | Riesgo aceptado |
> |---|---|
> | RT-1 | Raíz de confianza única: el propietario administra pines, políticas, código de los servicios, ledger y flujos |
> | RT-2 | Juicio sobre `INCIERTO`, suficiencia de la evidencia y representatividad del ensayo |
> | RT-3 | Rendición de cuentas y aceptación de riesgo concentradas en una persona |
> | RT-4 | Disponibilidad: enfermedad, viaje, pérdida de equipo o de clave (R-1…R-9 de la ENMIENDA) |
> | RT-5 | Compromiso de la cuenta de administración (nube, GitHub, clave) |
> | RT-6 | Sesgo de autorrevisión: quien diseñó el control lo revisa |
> | RT-7 | Pérdida de la clave del propietario o del verificador |
> | RT-8 | Obligaciones con terceros (clientes, procesadores, aseguradoras, normativa): **no evaluadas** |
>
> **CL-4.3** La aceptación es **expresa, firmada, versionada y con caducidad**. Una
> aceptación caducada, genérica o ausente es **STOP**.

### CL-5 Conservación de la responsabilidad y autorización final del propietario

> **CL-5.1** La **autorización final de toda mutación real es del propietario**,
> mediante su aprobación `owner` y su acto de autorización escrito.
>
> **CL-5.2** Las firmas del verificador y del observador son **condiciones
> necesarias, no suficientes**: sin ellas la mutación no procede (fallo cerrado);
> con ellas **no** se autoriza nada sin la aprobación del propietario. Ninguna
> combinación de firmas de servicio sustituye la del propietario.
>
> **CL-5.3** El propietario **no puede forzar** la firma de un servicio en el acto
> (CI-7). Si discrepa de un veto, el camino es un **cambio del servicio como acto
> propio** (CI-4), nunca una excepción durante la ejecución.
>
> **CL-5.4** Titular, propietario, firmante final y aceptante del riesgo coinciden
> en una persona. Se declara el **conflicto de intereses** (G-4) y se compensa
> con: implementación y ejecución por identidades de automatización trazables,
> revisión mecánica independiente y registro con testigo externo. La separación
> exigida por `closeout §5` (línea 298) se redefine como **separación de roles
> con conflicto declarado**, no como separación de personas (DS-6).
>
> **CL-5.5** El propietario conserva toda la responsabilidad. Los servicios no la
> asumen ni la diluyen.

### CL-6 Declaración obligatoria en toda acta

> Toda acta que use este contrato debe incluir, literalmente: «**Independencia de
> proceso y de clave. Sin revisión humana independiente. El propietario es la
> raíz de confianza y asume la responsabilidad. Suplente humano: no designado.**»
> No puede titularse «verificada por dos personas» ni «revisada por persona
> independiente».

### CL-7 Ámbito, vigencia y revocación

> **CL-7.1** Ámbito: **solo sandbox** (DS-7). No cubre el enmascarado permanente
> de SSM en PROD, ni efectos en PROD.
>
> **CL-7.2** Vigencia propuesta: ⟨N⟩ días desde la ratificación (propuesta: 90),
> revocable en cualquier momento. Caduca sola.
>
> **CL-7.3** Se invalida y obliga a repetir el ensayo si cambia: titular, clave,
> custodia, programa de un servicio (SHA), pines, regla de firewall del canal,
> host o `main` (desprotección).
>
> **CL-7.4** La designación posterior de un suplente humano **no retrofecha** y se
> acredita de nuevo conforme a §5 original.

### CL-8 Relación con los textos vigentes

Este contrato **no modifica por sí mismo** ningún texto. Si se ratifica, cada
cambio se hace en un commit propio, con `python scripts/bci.py fast` y Full CI
del SHA exacto, y un registro de decisión con ID y versión:

| Texto vigente | Cambio propuesto (sustituye solo la expresión indicada) |
|---|---|
| `host-pull-closeout-and-recovery.md` línea 220 (§4.2) «dos aprobaciones Ed25519 de personas distintas» | «dos aprobaciones Ed25519 de aprobantes independientes (persona o servicio de control independiente conforme a CL-1)» |
| Ídem, línea 257 (§4.3 paso 3) «dos personas presentes» y línea 275 «dos personas, dos claves» | «el propietario y, cuando exista, un tercero; la verificación independiente la aporta el verificador de CL-1» y «dos claves independientes» |
| Ídem, línea 298 (§5 Titular) | Separación redefinida según CL-5.4; el suplente se rige por `C8-AMD-1` (record separado) |
| Ídem, línea 338 (§7 hallazgo 6) «observador … distinto del propietario y del verificador del install» | Añadir «; puede ser un servicio de control independiente (CL-1.3)» |
| `host-agent-operations-runbook.md` línea 843; `host-agent-signer-accreditation.md` líneas 919-920 «persona distinta de quien ejecutó» | «revisor independiente (revisor automático conforme a CL-1 + separación de roles ejecutor/firmante) con la declaración de CL-6» |
| `host-agent-ed25519-custody.md` §5 D-E3 (línea 149) «Verificador humano independiente» | Resuelta por DS-2 |
| `host-agent-ed25519-custody.md` §3 paso 1 (líneas 82-84) | **No se cambia** (CL-2.5) |
| `broker-unit-and-a12-window.md`, `c8-accreditation-plan.md`, `c8-amendment-single-owner.md` | Alinear `T_PRE`, AE-4, AE-5, AE-6a, F-1, GA-* y plantillas de acta |

`host-agent-signer-accreditation.md` es leído por tests
(`test_bci_host_agent_bucket_guards.py`, `test_bci_host_agent_pollsignal.py`): su
cambio exige revisarlos y ejecutarlos.

## 3. Matriz consolidada DS-1…DS-7 para ratificación

«**Decisión (texto exacto de `9da1aefb`)**» reproduce literalmente la fila de
`docs/independence-single-owner-analysis.md` §8. «Coste recurrente»: dinero y
carga manual periódica. «Impacto operativo»: intervenciones nuevas del
propietario. Cuando una cifra no consta en el repositorio, se dice.

### DS-1

| Campo | Contenido |
|---|---|
| **Decisión (texto exacto)** | «¿Aceptar «control independiente» (CI-1…7) en lugar de «persona» en G-1, G-2 y G-3?» Opciones: «Sí por gate / no». Recomendación original: «G-2 sí; G-1 y G-3 solo con salvedad declarada» |
| **Recomendación definitiva** | **Sí por gate:** G-2 **sí**; G-1 **sí con salvedad** (CL-6); G-3 **sí solo para la verificación mecánica**, con la firma de responsabilidad y los `INCIERTO` en manos del propietario |
| **Justificación** | El código ya verifica identidades, no personas (`verify_dual`, `verify_evidence_attestation`). G-2 pide un rol pinneado distinto del propietario: un servicio lo cumple en letra y espíritu. G-1 y G-3 se sustituyen solo en lo mecánico (recalcular y comprobar); el juicio y la rendición de cuentas no se delegan |
| **Coste recurrente** | **0 €.** Carga manual: ninguna adicional; la salvedad CL-6 va en el acta |
| **Impacto operativo** | Cada acta lleva la declaración CL-6. G-1/G-3 siguen exigiendo la firma del propietario (CL-5) |
| **Depende de** | DS-2, DS-3, DS-6 |

### DS-2

| Campo | Contenido |
|---|---|
| **Decisión (texto exacto)** | «D-E3: ¿verificador humano o de servicio?» Opciones: «Humano / servicio / ambos». Recomendación original: «Servicio **además** de un tercero humano cuando exista» |
| **Recomendación definitiva** | **Servicio ahora; tercero humano opcional en el futuro.** D-E3 pasa a «verificador de servicio de control independiente; un humano independiente se **suma** cuando exista y no lo reemplaza» |
| **Justificación** | Sin personal no hay humano que designar, y mantener D-E3 como «humano» deja el gate irresoluble. Un servicio determinista no se cansa, no omite pasos y recalcula; lo que no da (juicio, responsabilidad) queda en CL-4/CL-5. Dejar abierta la suma de un humano evita cerrar la puerta a una revisión externa futura |
| **Coste recurrente** | **0 €** hoy. Si se añade un humano externo: coste a negociar (no evaluado) |
| **Impacto operativo** | Ninguno nuevo para el propietario; el verificador corre por su programa (CL-2.2) |
| **Depende de** | DS-1, DS-3 |

### DS-3

| Campo | Contenido |
|---|---|
| **Decisión (texto exacto)** | «Custodia de claves de servicio.» Opciones: «Medio separado offline / KMS no exportable». Recomendación original: «Medio separado; KMS solo si se aprueba el coste» |
| **Recomendación definitiva** | **Medio separado offline**, reutilizando medios que el propietario ya posee (sin compra). **No** adoptar KMS |
| **Justificación** | Cumple custody §3 paso 1 sin enmienda (CL-2.5). KMS exigiría crear recursos (no existe alias KMS de Bakatá, `aws-operational-readiness.md` línea 52), coste mensual y una enmienda de custodia, y la compatibilidad con Ed25519 en KMS **no está verificada** aquí. No añade independencia de raíz: el propietario seguiría administrando la política de la clave (RT-1) |
| **Coste recurrente** | **0 €** (medios existentes). KMS: coste por clave y por uso, **importe no verificado**; no asumido |
| **Impacto operativo** | Cada firma del verificador/observador requiere acceder a su medio (cuando se ejecute el acto). Verificación de custodia periódica propuesta: anual o ante cambio de equipo, 15 minutos |
| **Depende de** | DS-1, DS-2 |

### DS-4

| Campo | Contenido |
|---|---|
| **Decisión (texto exacto)** | «Testigo externo.» Opciones: «Solo ancla en Git / Rekor público». Recomendación original: «Ancla en Git; Rekor solo con autorización expresa» |
| **Recomendación definitiva** | **Solo ancla en Git** (CL-3). Rekor público queda **fuera** y solo con una autorización expresa e independiente |
| **Justificación** | Git ya existe; el historial público aporta orden y detección de reescritura sin infraestructura. Rekor público **publica de forma permanente**, y el código vigente verifica Ed25519 pinneado, no Sigstore (`qa-production-promotion.md` línea 257); sería evidencia complementaria, no un sustituto, con coste de privacidad. Rekor propio añadiría infraestructura sin añadir independencia |
| **Coste recurrente** | **0 €.** Un commit o tag por ancla (hash y números). Las anclas se hacen **a demanda antes de cada despliegue** (custody §6: `max_anchor_age` ≤ 7 días), no semanalmente en vacío |
| **Impacto operativo** | Un paso manual adicional por ancla: publicar la cabeza. Se **minimiza** incluyéndola en el registro del acto que ya se commitea. Desprotección de `main` ⇒ el testigo pasa a informativo (CL-3.3) |
| **Depende de** | Ceremonia de ancla (custody §3 paso 6) |

### DS-5

| Campo | Contenido |
|---|---|
| **Decisión (texto exacto)** | «Arrendamiento del enmascarado (§6.7).» Opciones: «Diseñar y ensayar / no». Recomendación original: «Diseñar antes de cualquier enmascarado fuera de sandbox» |
| **Recomendación definitiva** | **No** (complejidad evitable), **condicionada a DS-7 = solo sandbox**. Si en el futuro se decide enmascarar PROD de forma permanente, **esta decisión se reabre** y pasa a ser requisito |
| **Justificación** | §4. El arrendamiento solo ayuda cuando alguien puede usar el canal reabierto; sin actor, no rescata. Su único beneficio real —que el propietario que regresa sin clave o IP no dependa de SSH— se obtiene **más barato y con menos riesgo no enmascarando PROD** o con la consola. Añade temporizador en el host, renovaciones periódicas, nuevo código a revisar (RT-6) y reabre SSM justo cuando el propietario está ausente |
| **Coste recurrente** | **0 €** si no se implementa. Si se implementara: renovaciones periódicas del propietario (carga manual recurrente, frecuencia por definir) y mantenimiento del temporizador |
| **Impacto operativo** | Sin cambios. En sandbox basta la ventana con restauración de SSM en `T_RESTORE` y la disponibilidad declarada (GA-9) |
| **Depende de** | DS-7 |

**Nota sobre la revisión de DS-5.** `9da1aefb` recomendaba «diseñar antes de
cualquier enmascarado fuera de sandbox». Esa frase es **compatible** con la
recomendación actual (no se enmascara fuera de sandbox ⇒ no hay nada que diseñar),
pero el análisis comparativo de §4 convierte el diseño en innecesario. Se
registra la **revisión explícita** para que el propietario ratifique la versión
actual y no la anterior.

### DS-6

| Campo | Contenido |
|---|---|
| **Decisión (texto exacto)** | «Redefinir la separación de G-4 como separación de roles.» Opciones: «Sí / no». Recomendación original: «Sí, con conflicto declarado» |
| **Recomendación definitiva** | **Sí, con conflicto declarado** (CL-5.4) |
| **Justificación** | Con un único titular es imposible separar personas. Sí se pueden separar **identidades y acciones**: ejecuta y firma mecánicamente la automatización, aprueba el propietario. El conflicto de intereses (el titular que rescata certifica su propia preparación) no desaparece: se declara y se acepta (RT-3, RT-6) |
| **Coste recurrente** | **0 €** |
| **Impacto operativo** | Registrar en cada acto qué identidad implementó y ejecutó; el propietario firma solo como autoridad |
| **Depende de** | DS-1 |

### DS-7

| Campo | Contenido |
|---|---|
| **Decisión (texto exacto)** | «Alcance.» Opciones: «Solo sandbox / también PROD». Recomendación original: «Solo sandbox; PROD requiere análisis aparte (RT-4, RT-8)» |
| **Recomendación definitiva** | **Solo sandbox** (CL-7.1) |
| **Justificación** | En PROD, SSM enmascarado permanente + propietario único = sin rescate si el propietario no está (RT-4), y las obligaciones con terceros no están evaluadas (RT-8). El valor marginal de enmascarar PROD es pequeño: la autoridad `SendCommand` ya permanece cerrada (closeout §5 «Contingencia») y la acreditación del canal pull se apoya en A-12 de sandbox, Full CI, revisión y piloto de 7 días (runbook §3.6), no en el enmascarado de PROD |
| **Coste recurrente** | **0 €.** Consecuencia: el bloque de enmascarado de PROD (plan §11 / AE-6b) queda **diferido, no cancelado**, y SSM sigue instalado en PROD |
| **Impacto operativo** | Ninguna ventana PROD de enmascarado. Vigilancia opcional de `SendCommand` en PROD con la lectura periódica de solo lectura que ya existe; no se crean alarmas |
| **Depende de** | RT-4, RT-8 |

## 4. Determinación: arrendamiento autónomo de SSM

### 4.1 Qué es y qué problema pretende resolver

El **arrendamiento autónomo** (ANÁLISIS §6.7) es un diseño propuesto, **no
existente y no verificado**: el enmascarado se concede por un plazo; un
temporizador local en el host restablece SSM por sí solo al expirar, salvo que el
propietario lo renueve. Pretende que la indisponibilidad del propietario
(R-1…R-4) degrade a la línea base con SSM en lugar de dejar el host sin ruta de
rescate. **No se implementa aquí.**

### 4.2 Tres alternativas comparadas

| | **A. Arrendamiento autónomo** (enmascarado con caducidad y renovación) | **B. SSM sin enmascarar en PROD** (con `SendCommand` cerrado) | **C. Rescate por SSH/consola** (ENMIENDA: enmascarado solo en ventana de sandbox) |
|---|---|---|---|
| Alcance de enmascarado | PROD, renovable | Ninguno en PROD; sandbox solo en ventana | Solo sandbox, dentro de ventana, con `T_RESTORE` |
| Complejidad nueva | **Alta**: temporizador en host, renovación periódica, interacción con A12-1/A12-3, nuevo código a revisar (RT-6) | **Ninguna** | Ya prevista (GA-1…GA-11) |
| Carga manual recurrente | **Renovación periódica del propietario** | Ninguna | Una acta por ventana |
| Coste recurrente | Mantenimiento + renovaciones | 0 € | 0 € |
| Superficie de ataque en reposo | SSM **reabre** al expirar, justo cuando nadie vigila | Agente presente de forma permanente; autoridad `SendCommand` cerrada por IAM | Agente presente en PROD; enmascarado solo en sandbox y de forma temporal |
| Objetivo «salida de SSM» | Alcanzado (con reaperturas) | **No** en PROD (deferido) | **No** en PROD (deferido) |

### 4.3 Cobertura por escenario de indisponibilidad

| Escenario | A | B | C |
|---|---|---|---|
| **Propietario indisponible** (R-1, R-2, R-7) | Reabre SSM, pero **nadie lo usa** | SSM ya está, **nadie lo usa** | Nada; **nadie actúa** |
| Propietario disponible **sin clave/equipo o con otra IP** (R-3, R-4, R-5) | Solo tras expirar el arrendamiento | **SSM cubre** (solo identidad AWS) | SSH falla; la consola puede reparar la regla |
| **Pérdida de la identidad AWS/SSO** (R-6) | SSM necesita esa identidad; falla | SSM falla | **SSH cubre** (no depende de AWS) |
| **Agente SSM roto o host sin red** | No | No | No (consola de proveedor: reinicio/snapshot/restauración, **por verificar en el ensayo**) |
| Compromiso de credenciales del propietario (RT-5) | Reapertura periódica de una superficie | Superficie permanente, `SendCommand` cerrado | Enmascarado solo en sandbox |

Lectura honesta: **ninguna opción rescata sin un actor**; la diferencia entre
ellas es qué necesita el actor (clave+IP, identidad AWS, o ambas). B y C son
**complementarias**: B no depende de la clave ni de la IP; C no depende de AWS.
El arrendamiento A solo aporta el caso «el propietario vuelve y SSM ya está
reabierto», que B ofrece **siempre**, sin temporizador ni renovaciones.

### 4.4 Determinación

> **COMPLEJIDAD EVITABLE** para operación de propietario único con el alcance
> recomendado (DS-7: enmascarado solo en sandbox, en ventana con restauración).

Razones:

1. **Sin actor no hay rescate**: reabrir un canal que nadie va a usar no mejora
   nada; el único beneficio —que el propietario regrese sin clave o IP— lo
   cubre B (no enmascarar PROD) sin diseñar nada.
2. **Coste y riesgo propios**: añade un temporizador en el host, un ciclo
   manual de renovación (la intervención recurrente que se busca minimizar),
   código nuevo a revisar (RT-6) y modos de fallo (expiración durante un
   despliegue, interacción con A12-1 y A12-3), y reabre SSM precisamente cuando
   el propietario está ausente.
3. **No es requisito de la acreditación**: A-12 de sandbox solo necesita la
   ventana, la restauración (`T_RESTORE`) y la disponibilidad declarada del
   propietario (GA-9). La acreditación pull no depende del enmascarado de PROD.
4. **Lo que lograría en PROD se logra no enmascarando PROD** (alternativa B),
   con complejidad cero.

### 4.5 Cuándo dejaría de ser evitable (condición de reapertura)

Pasa a **INDISPENSABLE** únicamente si **ambas** condiciones se cumplen:

- el propietario decide **enmascarar SSM de forma permanente en PROD** (DS-7
  «también PROD», AE-6b), por ejemplo por una exigencia externa de que el agente
  esté ausente (RT-8); **y**
- no acepta la indisponibilidad indefinida sin degradación segura (RT-4).

Aun entonces caben alternativas a evaluar antes de elegir el arrendamiento: un
tercero humano de emergencia con credenciales selladas (contradice «sin personal»
y se descarta aquí) o aceptar el riesgo por escrito. **No** se recomienda
combinar «PROD enmascarado» con «DS-5 = No»: son incompatibles (§5.3).

Un **temporizador de ventana** puntual en sandbox (restablecimiento al vencer un
máximo ya fijado en el acto, sin renovaciones) es una **precaución opcional**
del procedimiento A-12, **distinta** del arrendamiento autónomo. No requiere
decisión DS y no se implementa aquí.

## 5. Ratificación agrupada

Cada grupo se firma con un **registro propio**; aprobarlos en la misma sesión no
los fusiona. Una aprobación de grupo no implica la de otro.

### 5.1 Grupos

| Grupo | Contenido | Por qué se aprueban juntos | Riesgo del grupo |
|---|---|---|---|
| **RG-1 Principios y reconocimiento** | DS-6; CL-4 (suplente y RT-1…RT-8); CL-5 (autoridad final); CL-6 (declaración en actas); CL-7 (ámbito, vigencia, revocación) | Son declaraciones del propietario; no crean recursos ni cambian el sistema; se refuerzan entre sí | Bajo (documental) |
| **RG-2 Independencia técnica** | DS-1, DS-2, DS-3, DS-4; CL-1, CL-2, CL-3 | Son interdependientes: la identidad (DS-3) define lo que se firma (DS-1/DS-2) y lo que se publica (DS-4) | Medio: define diseño sin crearlo |
| **RG-3 Alcance y SSM** | DS-7, DS-5 | DS-5 depende de DS-7; deben ser coherentes (§5.3) | Medio: fija qué NO se hace |

Fuera de estos grupos, con registro propio y **no incluido** aquí: **`C8-AMD-1`**
(el suplente), RTO ratificado, las 8 decisiones del propietario y las
autorizaciones de mutación de §6.

### 5.2 Tabla de ratificación (qué aprobar y con qué opción)

| Elemento | Opción recomendada | Grupo | Aprobable junto con |
|---|---|---|---|
| DS-6 | Sí, con conflicto declarado | RG-1 | CL-4, CL-5, CL-6, CL-7 |
| CL-4 / CL-5 / CL-6 / CL-7 | Texto de §2 | RG-1 | DS-6 |
| DS-1 | Sí por gate (G-2 sí; G-1 con salvedad; G-3 solo mecánico) | RG-2 | DS-2, DS-3, DS-4 |
| DS-2 | Servicio ahora; humano opcional futuro | RG-2 | DS-1, DS-3 |
| DS-3 | Medio separado offline | RG-2 | DS-1, DS-2 |
| DS-4 | Solo ancla en Git | RG-2 | DS-1…DS-3 |
| CL-1 / CL-2 / CL-3 | Texto de §2 | RG-2 | DS-1…DS-4 |
| DS-7 | Solo sandbox | RG-3 | DS-5 |
| DS-5 | No (evitable) | RG-3 | DS-7 |

### 5.3 Combinaciones compatibles e incompatibles

| Combinación | Resultado |
|---|---|
| DS-7 «solo sandbox» + DS-5 «No» | **Coherente** (recomendada) |
| DS-7 «también PROD» + DS-5 «No» | **Incoherente**: PROD enmascarado sin degradación segura; no ratificar |
| DS-7 «también PROD» + DS-5 «Diseñar y ensayar» | Coherente, pero **mayor complejidad** y reabre RT-4/RT-8 con su análisis aparte |
| DS-1 «sí» sin DS-3 | **Incoherente**: sin custodia separada CI-2 no se cumple |
| DS-3 «KMS» | Exige enmienda de custody y compra; **fuera** de este contrato |
| DS-4 «Rekor público» | Requiere autorización expresa de publicación; **fuera** de este contrato |

### 5.4 Orden sugerido (mínimas sesiones)

1. **Sesión única de ratificación de diseño:** RG-1, RG-2 y RG-3, con tres registros.
2. En esa misma sesión, y **como registros separados**, `C8-AMD-1`, el RTO y las
   8 decisiones del propietario (no son parte de este documento).
3. Las mutaciones (§6) **después**, cada una con su acto.

## 6. Separar ratificar diseño de autorizar mutaciones reales

**Ratificar** fija reglas y criterios. **No** crea ni cambia nada. Cada mutación
siguiente exige su **autorización propia** (SHA, intervalo UTC, alcance, rollback;
`docs/broker-unit-and-a12-window.md` §4) y **no** está cubierta por RG-1, RG-2 ni RG-3.

| Mutación | Qué haría | Autorización necesaria (nombre de trabajo) | Depende de | Reversión |
|---|---|---|---|---|
| M-1 Ceremonia de claves | Generar las claves de verificador y observador en sus medios; registro de custodia | `ACT-KEYS-CEREMONY` | RG-2 | Revocar, avanzar época, rotar |
| M-2 Pines y registro en Control | Fijar pines y huellas fuera del dossier; instalar registro, trust y ancla | `ACT-PINS` | M-1 | Registro nuevo con época avanzada |
| M-3 Rol de solo lectura del observador | Crear en AWS la identidad de solo lectura propuesta (gen16 F3/F10) | `ACT-OBSERVER-ROLE` | RG-2 y revisión IAM | Retirar el rol |
| M-4 Programas verificador y observador | Implementar, probar offline y fijar por SHA en el repositorio | PR normal con Full CI del SHA | RG-2 | Revertir el commit |
| M-5 Publicación del testigo | Publicar la cabeza de la ancla en el historial Git | `ACT-WITNESS` (por ancla) | M-2 | No reversible (historial público); solo anotar |
| M-6 Enmienda de textos | Aplicar los cambios de CL-8 en commit docs-only | `ACT-AMEND-DOCS` | RG-1, RG-2, RG-3 | Revertir el commit |
| M-7 Uso en ventana | Ejecutar verificador/observador dentro de AE-2…AE-5 | Actos de ventana (`broker-unit-and-a12-window.md` §4) | M-1…M-6, `C8-AMD-1`, RTO, GA-* | Según cada bloque |
| M-8 Opciones descartadas | KMS, Rekor público, arrendamiento autónomo, claves en línea | Acto propio **si alguna vez** se elige | Decisión distinta de la recomendada | — |

Reglas:

1. Ninguna aprobación de §5 concede GO operativo.
2. Una mutación no se autoriza «por silencio» ni por haber ratificado el diseño.
3. Un GO de sandbox no se traslada a PROD.
4. Las firmas de servicio **nunca** autorizan una mutación (CL-5.2).

## 7. Costes y carga recurrente consolidados

| Concepto | Dinero | Carga manual | Frecuencia propuesta |
|---|---|---|---|
| Servicios verificador y observador (CL-1) | 0 € | Ninguna al ejecutar (corren por su programa) | Por acto |
| Custodia en medios separados (DS-3) | 0 € (medios existentes) | Verificación de custodia y huella | Anual o ante cambio de equipo (~15 min) |
| Ancla firmada (custody §3 paso 6) | 0 € | Firma offline del propietario | **A demanda antes de cada despliegue** (≤ 7 días de antigüedad), no periódica en vacío |
| Testigo en Git (DS-4) | 0 € | Publicar la cabeza (una vez por ancla) | Por ancla |
| Registro de decisión y acta (CL-4, CL-6) | 0 € | Firma | Por ventana y por caducidad (propuesta 90 días) |
| Enfriamiento ante cambios del servicio (CI-4) | 0 € | Esperar el plazo | Por cambio (propuesta ≥ 24 h) |
| Arrendamiento autónomo (DS-5) | 0 € si no se implementa | **Renovación periódica** (evitada) | — |
| KMS / Rekor público (DS-3 / DS-4 alternativas) | Coste **no verificado** / 0 € con publicación permanente | — | Fuera de contrato |

Los valores de frecuencia, enfriamiento y vigencia son **propuestas**: se fijan
al ratificar.

## 8. Qué sigue en NO-GO tras ratificar RG-1, RG-2 y RG-3

- `C8-AMD-1` (suplente) con su record propio; el RTO escrito; las 8 decisiones del
  propietario; la decisión sobre los gates que siguen sin cubrirse **por completo**:
  **presencia de dos personas (G-5)** y la parte humana de G-3/G-4.
- Ceremonia, pines, rol de solo lectura, programas y enmiendas (M-1…M-6), cada
  uno con su acto.
- Ensayo de C8 en sandbox, ensayo de PROD en solo lectura (ENMIENDA §9), acta con
  la declaración CL-6 y la revisión del propietario.
- Full CI del SHA exacto en cada commit de enmienda.
- **C8 no queda acreditado por ratificar nada de este documento.** Solo el ensayo
  autorizado, con evidencia y acta, acredita.

## 9. Riesgos que introduce esta propuesta

| ID | Riesgo | Mitigación |
|---|---|---|
| N-1 | **Falsa sensación de independencia**: un servicio del mismo dueño se confunde con un tercero | CL-6 obligatoria; prohibido titular «dos personas» |
| N-2 | Un **bug en el verificador** firma lo que no debe, o bloquea sin razón | Vectores de prueba fijos, pruebas negativas, SHA fijado; falla cerrado |
| N-3 | **Pérdida de la clave** del verificador u observador bloquea las ventanas | Falla cerrado; respaldo sellado y rotación ensayada (RT-7) |
| N-4 | El propietario **cambia el servicio para obtener su firma** | Cambio como acto propio con enfriamiento y registro en testigo (CI-4, CI-6); no elimina RT-1 |
| N-5 | El testigo en Git se debilita (`main` desprotegida, repositorio privado) | CL-3.3: pasa a informativo y se anota |
| N-6 | Divergencia entre documentos (por ejemplo estado de las protecciones de `production`) | Verificar antes del acto; no suponer |

## 10. Plantilla de registro de ratificación

```text
REGISTRO DE RATIFICACIÓN - PROPUESTA CONTRACTUAL PROPIETARIO ÚNICO
Versión: ⟨v⟩    Fecha/hora UTC: ⟨…⟩    SHA base: ⟨9da1aefb o vigente⟩
Propietario: ⟨nombre⟩   Titular: Ardi   ¿Misma persona?: sí
Suplente humano: NO DESIGNADO (este registro no lo cumple)

GRUPO RG-1  Principios y reconocimiento
  DS-6: ⟨sí/no⟩   CL-4: ⟨ratifico/no⟩   CL-5: ⟨…⟩   CL-6: ⟨…⟩   CL-7: ⟨…⟩
GRUPO RG-2  Independencia técnica
  DS-1: ⟨sí por gate: G-1 ⟨…⟩ G-2 ⟨…⟩ G-3 ⟨…⟩⟩   DS-2: ⟨servicio/humano/ambos⟩
  DS-3: ⟨medio separado/KMS⟩   DS-4: ⟨ancla en Git/Rekor público⟩
  CL-1: ⟨…⟩  CL-2: ⟨…⟩  CL-3: ⟨…⟩
GRUPO RG-3  Alcance y SSM
  DS-7: ⟨solo sandbox/también PROD⟩   DS-5: ⟨no/diseñar y ensayar⟩
  Coherencia (§5.3) comprobada: ⟨sí/no⟩

PARÁMETROS: vigencia ⟨N⟩ días; enfriamiento ⟨h⟩; cadencia de ancla ⟨a demanda ≤ 7 d⟩
RIESGOS ACEPTADOS: RT-1…RT-8 (CL-4.2). Caducidad: ⟨fecha⟩.
DECLARO que esta ratificación fija diseño y reglas y NO autoriza ninguna
mutación real (M-1…M-8), no declara C8 cumplido y no sustituye a C8-AMD-1.

Firma del propietario: ⟨…⟩
```

## 11. Qué NO hace este documento

- No ratifica `C8-AMD-1`, DS-1…DS-7 ni ningún grupo, y no declara C8, A-12, el
  broker ni el canal pull acreditados.
- No crea claves, identidades, roles, pines, anclas, registros ni commits de
  enmienda; no instala ni ejecuta nada.
- No implementa ni diseña en detalle el arrendamiento autónomo: solo lo evalúa.
- No evalúa obligaciones con terceros (RT-8), el coste de KMS, la compatibilidad
  de Ed25519 en KMS, la validación de integridad de trails ni el estado vivo de
  las protecciones de GitHub.
- No modifica ningún otro fichero.

## 12. Fuentes y límites

Fuentes en `9da1aefb`: `docs/independence-single-owner-analysis.md` (§0, §2,
§3, §4, §6, §7, §8); `docs/c8-amendment-single-owner.md`;
`docs/c8-accreditation-plan.md`; `docs/broker-unit-and-a12-window.md` (§4);
`docs/host-pull-closeout-and-recovery.md` (líneas 220, 257, 275, 298, 338);
`docs/host-agent-ed25519-custody.md` (§3, §5, §6);
`docs/host-agent-operations-runbook.md` (§3.6, línea 843);
`docs/host-agent-signer-accreditation.md` (§2.6);
`infra/ops-control/release_dual_approval.py` y `release_pull_closeout.py`;
`docs/aws-operational-readiness.md` (línea 52); `docs/qa-production-promotion.md`
(línea 257); `docs/bakata-control-release-pipeline.md` (BCO-08g). Solo lectura;
sin ejecución. Las cifras de vigencia (90 días), enfriamiento (24 h), cadencia y
verificación de custodia son **propuestas**. Los IDs (`CL-*`, `RG-1`…`RG-3`, `M-*`,
`N-*`, `ACT-*`) son nombres de trabajo.

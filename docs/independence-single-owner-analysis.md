# Independencia con propietario único: qué puede cubrir un servicio y qué exige otra persona

**Estado al 2026-12-18: análisis; no ratifica nada.** Este documento **no
ratifica `C8-AMD-1`, no declara C8 cumplido, no modifica ningún contrato, no
designa ni simula a nadie y no ejecuta nada** (sin AWS/SSM/Docker/red, sin
BAB/BBR). Línea base de las citas: commit `b75dfb11`.

Premisa dada por el operador: **Ardi y el propietario son la misma persona**.
Empresa de propietario único, sin personal ni infraestructura adicional.
Complementa `docs/c8-amendment-single-owner.md` (§2 identificó los gates de dos
personas sin resolverlos) y `docs/c8-accreditation-plan.md`.

## 0. Conclusiones clave

1. **Un servicio puede sustituir a una persona solo en la parte *mecánica* de
   la independencia**: identidad y clave propias, recálculo de la evidencia
   desde fuentes que el actor no controla, registro a prueba de manipulación
   posterior, revisión determinista y fallo cerrado. Eso previene errores,
   repeticiones, deriva de alcance y el compromiso de **una** credencial o
   estación.
2. **Un servicio no puede sustituir**: la responsabilidad personal, el juicio
   sobre evidencia dudosa, la disponibilidad humana ante un incidente, la
   presencia física, ni el conflicto de intereses del único titular. Esas piezas
   quedan **irreduciblemente** en manos del propietario (§7).
3. **El código vigente no verifica personas, verifica identidades.**
   `release_dual_approval.verify_dual` exige `signer_id` y `fingerprint`
   distintos (líneas 198-212); el observador exige `signer_id ≠ owner_sub`
   (`release_pull_closeout.verify_evidence_attestation`, líneas 558-570). Un
   verificador/observador de software con clave y `signer_id` propios **pasa la
   máquina**. Lo que no pasa es la **letra del contrato** («personas distintas»,
   «dos personas presentes»), y eso solo lo cambia una decisión escrita del
   propietario (§3).
4. **Techo de independencia:** con un propietario único, todos los servicios,
   claves, pines, políticas y flujos cuelgan de la **misma raíz de confianza**
   (las credenciales de administración del propietario). Un servicio da
   *independencia de proceso y de clave*, no *independencia de voluntad ni de
   raíz*. El compromiso de esa raíz anula todos los controles a la vez (§7,
   RT-1/RT-5).
5. **Solución mínima sin personal ni compra de infraestructura (§6):** tres
   identidades Ed25519 distintas (propietario, verificador, observador) con
   custodia en medios distintos; un verificador y un observador deterministas,
   versionados por SHA, que recalculan y firman solo si coincide; ledger
   existente con ancla externa; revisores automáticos ya presentes (Full CI,
   colector A-12, Access Analyzer); separación de **roles** (ejecuta la
   automatización, aprueba el propietario); y reversión por defecto seguro
   (el enmascarado de SSM como *arrendamiento* que caduca solo).
6. **Resultado por gate (§4):** observador (G-2) **sí** sustituible por un
   servicio; doble firma del rollback (G-1) **sí en lo mecánico**; acta A-12
   (G-3) y titular ≠ implementador/firmante (G-4) **solo parcialmente** (la
   verificación y la separación de roles sí; la responsabilidad y el conflicto de
   intereses no); presencia de dos personas (G-5) y suplente (G-6) **no**.
   Todos los sustituibles requieren además enmienda de su texto (§5).
7. **Qué NO resuelve nada de lo anterior:** C8 sigue en **NO-GO**; esto no
   concede GO alguno.

## 1. Método: qué protege cada requisito de «independencia»

Antes de decidir si un servicio sirve, hay que saber **qué riesgo** cubre el
requisito. Cinco funciones distintas se mezclan bajo «persona distinta»:

| Función | Riesgo que cubre | ¿Lo puede dar un servicio? |
|---|---|---|
| F-1 Separación de clave/identidad | Una sola credencial comprometida o mal usada autoriza todo | **Sí** (claves e identidades propias) |
| F-2 Separación de custodia | Un solo dispositivo/medio robado o fallado | **Parcial** (medios distintos; misma raíz de nube) |
| F-3 Verificación independiente de los hechos | Error o evidencia fabricada por quien ejecuta | **Sí** si recalcula desde fuentes que el actor no controla |
| F-4 Juicio y responsabilidad | Evidencia dudosa, contexto, rendición de cuentas | **No** (no hay sujeto que responda) |
| F-5 Disponibilidad y presencia | Nadie puede actuar cuando el titular no está | **No** (solo reduce la necesidad de actuar) |

Modelo de amenaza razonable para una empresa unipersonal: error del propio
propietario, credencial o estación comprometida, bug de automatización,
repetición/deriva. **No** se modela al propietario como adversario de sí mismo:
es quien asume el riesgo. Obligaciones frente a terceros (clientes,
procesadores de pago, aseguradoras, normativa) **no se identifican en el
repositorio** y no se evalúan aquí; si existen, pueden exigir revisión humana
externa y priman sobre este análisis.

## 2. Requisitos de independencia por categoría

### 2.1 Técnicos (lo que el sistema verifica o puede verificar)

| ID | Requisito | Hoy | ¿Servicio? | Por qué |
|---|---|---|---|---|
| T-1 | `signer_id` y huella distintos entre firmantes | Exigido en código (`verify_dual`, líneas 209-211) | **Sí** | Capacidad técnica: una clave y un `signer_id` de servicio bastan |
| T-2 | Rol y propósito separados por acto; pines **fuera del dossier** | Exigido (`ROLES`, propósitos por acto, líneas 40-55) | **Sí** | Capacidad técnica; los pines los fija Control, no el firmante |
| T-3 | Custodia en dominio de compromiso distinto | Requerida por la ceremonia: custodia separada de propietario y verificador (custody §3, líneas 76-80) | **Parcial** | Medios/dispositivos distintos sí; pero el propietario custodia todos (raíz común) |
| T-4 | Evidencia recalculada desde fuentes ajenas al ejecutor | Requerida: «evidencia independiente» (closeout §1 y §3) | **Sí** | Capacidad técnica: S3 versionado, recibos, sondas externas, CloudTrail |
| T-5 | Registro a prueba de manipulación y orden temporal | Ledger de S3 con `If-None-Match`, `signed_at` posterior, ancla encadenada (`prev_anchor_sha256`) | **Sí (detección)** | Detecta reescrituras; no las impide al administrador |
| T-6 | Capacidad de firma separada del actor («doble control por software») | No existe | **Parcial** | Una clave utilizable solo por un camino de código revisado; el administrador puede cambiar el camino |
| T-7 | Revisión determinista de cambios y evidencias | `bci fast/full`, `host_agent_a12.py`, `systemd-analyze verify`, Access Analyzer (BCO-08e) | **Sí (mecánico)** | Capacidad técnica; no juzga lo que no está especificado |
| T-8 | Observador con identidad de solo lectura | Propuesto, no creado: `BakataControlGen15VerifierObserver` (gen16, F3/F10, línea 230) | **Sí** | Capacidad técnica; requiere su creación autorizada |

### 2.2 Contractuales (lo que los textos vigentes exigen)

«Contractual» aquí significa **el texto normativo del repositorio**, que solo el
propietario puede enmendar. Obligaciones con terceros: no evaluadas (§1).

| ID | Requisito | Dónde | ¿Servicio? | Por qué |
|---|---|---|---|---|
| C-1 | «Personas distintas», «dos personas», «persona con nombre» | closeout líneas 220, 257, 275, 298; runbook línea 843; signer líneas 919-920 | **No tal como están escritos** | **Exigencia contractual**, no técnica: el texto nombra personas; un servicio puede cumplir la máquina pero no la letra |
| C-2 | Acta/firma como acto de **responsabilidad** (titular y propietario) | closeout §5 «Evidencia»; runbook §3.5 | **No** | No hay sujeto que responda; un servicio da una atestación mecánica, no una asunción de responsabilidad |
| C-3 | Titular ≠ firmante del A-12 final ≠ implementador | closeout línea 298 | **No** (parcial por roles) | Es **conflicto de intereses**: quien rescata no debe certificar su propia preparación; con un único titular persiste |
| C-4 | Aceptación expresa del riesgo | `c8-amendment-single-owner.md` Anexo A | **No** | Solo quien asume el riesgo puede aceptarlo |
| C-5 | Verificador **humano** independiente (D-E3) | custody línea 149, estado «pendiente» | **Decisión del propietario** | Es una *recomendación pendiente*, no un hecho cerrado; el propietario puede decidir otra cosa |
| C-6 | Custodia: claves generadas «en la estación offline de su titular, nunca en host, CI, S3 ni Git» | custody §3 paso 1 (líneas 82-84) | **Fricción** | Una clave de servicio **en línea** contradice la letra; exige enmienda o claves no exportables |

**Precedente en el repositorio.** `docs/bakata-control-release-pipeline.md`,
BCO-08g (línea 147), ya decidió que la separación humana independiente «no se
exige durante la etapa unipersonal» para el **pipeline de Control** (GitHub
`production`), distinguiendo «aprobación explícita» de «separación humana
independiente», y manteniendo CI, procedencia, permisos mínimos, backup,
rollback y registro. Es útil como **criterio de método**, pero:

- su alcance es el pipeline de Control, **no** el Host Agent ni C8 ni A-12;
- declara no ser evidencia de configuración ni autorización de instalación;
- su propia cláusula final prohíbe usarlo «para eludir restricciones de otras
  operaciones».

No se extiende por analogía: cada gate necesita su decisión. Además, el estado
de las protecciones de GitHub `production` es **inconsistente entre documentos**
(BCO-08e: capturado como protegido; `recovery-ssm-exit-expediente.md` línea 258:
«HOY AUSENTE»), así que no puede darse por supuesto.

### 2.3 Operativos (lo que alguien debe hacer o estar)

| ID | Requisito | ¿Servicio? | Por qué |
|---|---|---|---|
| O-1 | Presencia de dos personas al abrir la ventana (closeout línea 257; `T_PRE`) | **No** | Presencia física y segunda mirada; un servicio sustituye el *checklist*, no la presencia |
| O-2 | Disponibilidad ante incidente (suplente) | **No** | Capacidad humana de actuar; se reduce la *necesidad* con reversión automática (§6.7) |
| O-3 | Juicio ante evidencia `INCIERTA` o fuera de checklist | **No** | Requiere interpretación y asunción de responsabilidad |
| O-4 | Revisión de cambios de código | **Parcial** | CI es revisor mecánico con identidad propia; el propietario sigue siendo quien fusiona (`prevent self-review` desactivado, BCO-08g) |
| O-5 | Ceremonia y rotación de claves | **No** | Actos de custodia física; sin respaldo humano, la pérdida de la clave bloquea (falla cerrado) |
| O-6 | Vigilancia de caducidades (ancla ≤7 días, enmienda, ventana) | **Sí** | Capacidad técnica: temporizadores y alertas automáticas |

## 3. ¿Puede una enmienda convertir «persona» en «control independiente»?

Sí en el plano formal: el propietario es la autoridad del contrato. Pero la
sustitución debe escribirse como **criterios verificables**, no como una
relajación sin definición. Propuesta de definición de **Control Independiente
(CI)**, aplicable a un verificador/observador de servicio:

| ID | Criterio de CI | Verificable por |
|---|---|---|
| CI-1 | Identidad y clave propias (`signer_id`, huella distintos de la clave del propietario), fijadas en pines **fuera del dossier** | `verify_dual` / pines de Control |
| CI-2 | Custodia en un medio distinto del de la clave del propietario; sin copia en host, CI ni Git (o enmienda de custody §3 para claves no exportables) | Inventario de custodia; huellas |
| CI-3 | Recalcula los hechos desde **fuentes que el actor no controla en el acto** (S3 versionado, recibos, sondas externas, CloudTrail), nunca desde la salida del ejecutor | Código del verificador + vectores de prueba |
| CI-4 | Programa **fijado por SHA** y versionado; su cambio, el de sus pines o el de su política es un acto propio, con enfriamiento y registro | Hash del programa en el acta; entrada en ledger |
| CI-5 | **Fallo cerrado**: ante discrepancia, no firma | Pruebas negativas |
| CI-6 | Entradas y resultado registrados en el ledger con ancla externa (§6.4) | Ledger y ancla |
| CI-7 | El actor no puede **forzar** la firma: el servicio firma solo si recalcula | Diseño y prueba negativa |

Límite explícito: CI-4 y CI-7 son **parciales** mientras el propietario
administre el programa, los pines y la política: puede alterarlos, y el registro
solo lo hará *visible* después. La enmienda debe declarar esa limitación (§7,
RT-1) y no llamar «independencia humana» a lo que es independencia de proceso.

## 4. Análisis por gate de dos personas

Los cinco gates identificados en `c8-amendment-single-owner.md` §2, más el
suplente (G-6). Para cada uno: ¿puede un servicio independiente sustituir a la
persona?, ¿por qué?, solución mínima y residual.

### G-1 Doble firma Ed25519 del rollback pull

| Aspecto | Análisis |
|---|---|
| Fuente | closeout §4.2 (línea 220: «dos aprobaciones Ed25519 de personas distintas»), §4.3 paso 4 (línea 275); `release_dual_approval` (propósitos `pull-rollback-release-owner` / `-verifier`) |
| Qué impone el código | Dos aprobaciones válidas, roles y propósitos distintos, claves **pinneadas fuera del dossier**, mismo digest, `signed_at` posterior; rechaza `signer_id` o huella repetidos (`approval-not-independent`). **No distingue humanos.** |
| ¿Sustituye un servicio? | **Sí en lo técnico; no en la letra.** |
| Por qué | *Capacidad técnica:* un verificador de software con clave y `signer_id` propios satisface la máquina y puede hacer algo más útil que una firma humana apresurada: recalcular el digest de la evidencia de recuperación, el estado del recibo, el latch, el journal y la solicitud sucesora, y negarse a firmar si no coinciden. *Exigencia contractual:* closeout §4.2/§4.3 dicen «personas» y «dos personas, dos claves»; custody D-E3 recomienda un verificador **humano**; custody §3 paso 1 exige la clave en una estación offline de su titular. |
| Solución mínima | Clave `verifier` **distinta**, en un medio **distinto** (token de hardware u otro soporte offline), usada **solo** a través de un programa verificador versionado que recalcula (CI-3) y firma únicamente si coincide (CI-5/CI-7). La clave `owner` firma por separado. El propietario invoca ambos, pero la segunda firma es una **atestación de un proceso**, no una segunda opinión humana. |
| Qué exige enmienda | closeout §4.2/§4.3 («personas» → «control independiente CI-1…CI-7»); D-E3; custody §3 paso 1 si la clave del verificador fuera no exportable. |
| Residual | RT-1 (misma raíz), RT-2 (juicio) y RT-6 (sesgo de autorrevisión: el propietario fija el código del verificador). El verificador detecta error mecánico, no un criterio equivocado del propietario. |

### G-2 Observador distinto del propietario

| Aspecto | Análisis |
|---|---|
| Fuente | closeout §7 hallazgo 6 (línea 338); `release_pull_closeout.verify_evidence_attestation` (rol `observer`, propósito `pull-closeout-evidence-observer`, líneas 558-570) |
| Qué impone el código | Clave `observer` pinneada, **`signer_id ≠ owner_sub`** (quien autorizó el install), firma posterior al fin del install y a la observación. |
| ¿Sustituye un servicio? | **Sí. Es el gate donde el servicio encaja mejor.** |
| Por qué | *Capacidad técnica:* el texto pide un **rol** pinneado y distinto del propietario y del verificador del install, no una persona concreta; un observador de software con identidad de solo lectura (T-8) cumple la máquina y la letra de «distinto del propietario». *Exigencia contractual residual:* D-E3 («verificador humano independiente») es recomendación pendiente; el propietario debe decidirla. |
| Solución mínima | Observador automático con **clave `observer` propia** (distinta de `owner` y de `verifier`) y rol de lectura. Sus fuentes deben ser **ajenas al adaptador del install**: sondas HTTPS externas de salud/versión, versiones de S3 del recibo, `readlink`/montajes solo si se obtienen por canal que el ejecutor no controla, CloudTrail. Firma el payload `evidence_attestation_payload` (correlation_id, operation_id, receipt_sha256, evidence_sha256) tras el install. |
| Qué exige enmienda | Solo la decisión sobre D-E3 y la creación autorizada del rol de solo lectura (gen16 F3/F10, propuesto, no creado). |
| Residual | Si observador y verificador comparten custodia o raíz, el control se reduce a *dos procesos del mismo dueño*. Una medición externa (p. ej. HTTPS público) es independiente del host pero **no prueba** estado interno (journal, montajes). |

### G-3 Acta A-12 firmada por persona distinta

| Aspecto | Análisis |
|---|---|
| Fuente | runbook línea 843 (bundle revisado por persona distinta de quien instaló/ejecutó); signer §2.6 líneas 919-920 (tabla firmada por persona distinta de quien ejecutó) |
| Qué impone | Ninguna comprobación de código: es **requisito de procedimiento** del acta. |
| ¿Sustituye un servicio? | **Parcialmente: la verificación sí; la firma de responsabilidad no.** |
| Por qué | *Capacidad técnica:* los criterios A12-1…A12-8 y E-INSTALL/E-ROLLBACK/E-CLOSEOUT son **mayormente numéricos o verificables** (`host_agent_a12.py` ya calcula `verdict`/`stable` con dos exportaciones idénticas; las diferencias de marcas son aritmética). *Exigencia contractual:* el acta es un acto de **responsabilidad**; un servicio no responde, y el contrato dice «persona distinta». Los casos `INCIERTO` requieren juicio (O-3). |
| Solución mínima | (1) **Separar roles, no personas:** el ejecutor de la ventana es una automatización con identidad propia y trazable (runbook ejecutado por herramienta/agente), y el propietario actúa **solo como revisor y firmante**; así «quien ejecutó» ≠ «quien firma» en identidad y acción. (2) Un **revisor automático** recalcula la tabla A12-1…8 y las E-* desde el bundle y emite un veredicto con su clave (CI-1…CI-7). (3) El propietario firma el acta **declarando** que no hubo revisión humana independiente. |
| Qué exige enmienda | runbook §3.5/línea 843 y signer §2.6: «persona distinta» → «revisor independiente (humano o CI) + separación de roles ejecutor/firmante». **No tocar** `host-agent-signer-accreditation.md` sin revisar los tests que lo leen. |
| Residual | RT-3 (rendición de cuentas), RT-6 (autorrevisión). Una acreditación firmada solo por el propietario nunca es equivalente a una revisada por un tercero: debe llevar esa salvedad. |

### G-4 Titular distinto del implementador y del firmante

| Aspecto | Análisis |
|---|---|
| Fuente | closeout §5, fila Titular (línea 298) |
| Qué impone | Ninguna comprobación de código; separación organizativa. |
| ¿Sustituye un servicio? | **No en el conflicto de intereses; sí en el rol de implementador y en la firma mecánica.** |
| Por qué | *Implementador:* los cambios del repositorio los implementan hoy herramientas/agentes con identidad propia, de modo que «implementador ≠ titular» **puede cumplirse por separación de roles**, si queda registrado quién (qué identidad) implementó cada cambio. *Firmante del A-12 final:* la firma de aceptación es del propietario por definición; el servicio puede firmar una **atestación mecánica**, no la decisión de autorizar el enmascarado. *Conflicto de intereses:* el titular que rescata es quien certifica su propia preparación; ningún servicio lo elimina, porque el titular sigue siendo quien decide, configura los servicios y acepta. |
| Solución mínima | Registrar identidades de implementador (automatización) y de ejecución; que el **firmante mecánico** del A-12 final sea el revisor automático (CI-1…7) y el propietario firme **únicamente** como autoridad que acepta; declarar el conflicto en el acta y en el Anexo A. |
| Qué exige enmienda | closeout línea 298: la separación se redefine como **separación de roles + conflicto declarado y aceptado**, no como separación de personas. |
| Residual | RT-3 y RT-6 **irreductibles**: el mismo propietario decide, supervisa, acepta y responde. |

### G-5 Dos personas presentes (apertura de ventana y recuperación)

| Aspecto | Análisis |
|---|---|
| Fuente | closeout §4.3 paso 3 (línea 257); `broker-unit-and-a12-window.md` §2.4 paso 0 y `T_PRE` |
| ¿Sustituye un servicio? | **No.** Solo sustituye la parte de «segunda mirada». |
| Por qué | *Capacidad técnica:* una **lista de comprobación ejecutable** (preflight determinista que se detiene si algo falla) reemplaza la segunda mirada sobre hechos comprobables. *Exigencia operativa:* la presencia es disponibilidad y capacidad de reacción física; no es programable. |
| Solución mínima | Preflight automático obligatorio antes de `T_MASK` con parada por defecto; enfriamiento entre preparar y firmar; reversión por defecto seguro (§6.7). |
| Residual | Si todo falla simultáneamente, no hay una segunda persona que intervenga (R-1…R-9 de `c8-amendment-single-owner.md` §6). |

### G-6 Suplente (referencia)

No sustituible por un servicio: es **disponibilidad humana**. Es el objeto de
`C8-AMD-1`, que este documento **no ratifica**. La reducción real de riesgo que
sí puede aportar la automatización es **disminuir la necesidad de un humano**:
que los estados de fallo vuelvan solos a la línea base (§6.7).

### Matriz resumen

| Gate | ¿Servicio sustituye? | Capacidad técnica | Exigencia contractual | Irreducible |
|---|---|---|---|---|
| G-1 Doble firma rollback | Sí (mecánico) | Sí | Letra «personas»; D-E3; custody §3 | Juicio y raíz común |
| G-2 Observador | **Sí** | Sí | D-E3 (decisión) | Mediciones solo externas |
| G-3 Acta A-12 | Parcial | Sí (verificación) | Letra «persona distinta» | Responsabilidad e `INCIERTO` |
| G-4 Titular ≠ implementador/firmante | Parcial (roles) | Sí (roles e identidades) | Conflicto de intereses | **Conflicto y responsabilidad** |
| G-5 Presencia | No | Solo checklist | Presencia | Presencia y reacción |
| G-6 Suplente | No | Reduce necesidad | Disponibilidad | Disponibilidad |

## 5. Qué cambia en los textos si se adopta (sin hacerlo aquí)

| Texto | Cambio mínimo si el propietario lo decide |
|---|---|
| closeout §4.2/§4.3 | Aceptar «aprobación de control independiente» (CI-1…7) en el rol `verifier` |
| closeout §7.6 y D-E3 | Aceptar observador de servicio con rol de solo lectura |
| closeout §5 (Titular/Gate) | Redefinir separación como **de roles** + conflicto declarado (y, por separado, `C8-AMD-1`) |
| runbook línea 843, signer §2.6 | Revisor independiente = revisor automático + separación ejecutor/firmante; sin tocar tests existentes |
| custody §3 paso 1 | Solo si hay claves **no exportables** o de servicio en línea |
| `broker-unit-and-a12-window.md` y `c8-accreditation-plan.md` | Alinear `T_PRE`, AE-4, AE-5, AE-6a y el acta |

Cada cambio es un commit propio, con `bci fast` y Full CI del SHA exacto, y un
registro de decisión del propietario con ID y versión.

## 6. Solución mínima compatible con propietario único

Restricciones: sin contratar personal, sin comprar infraestructura, sin ejecutar
nada ahora. Solo piezas **ya presentes** en el repositorio y su AWS, más
decisiones. Lo que requeriría crear recursos va marcado y exige autorización.

### 6.1 Tres identidades Ed25519, tres custodias

| Identidad | Rol | Custodia | Uso |
|---|---|---|---|
| `owner` | Propietario/titular (Ardi) | Hardware u offline del propietario | Autoriza instalaciones y rollbacks |
| `verifier` | Verificador de servicio | **Medio distinto** del de `owner` | Solo a través del programa verificador |
| `observer` | Observador de servicio | **Medio distinto** de ambos | Solo a través del programa observador |

Cada una con `signer_id` y huella distintos, pinneadas por Control **fuera del
dossier** (custody §3 paso 4). Sin claves de servicio en el host, en CI ni en
Git, conforme a custody §3 paso 1. Alternativa que **requiere decisión y
compra**: una clave no exportable en KMS con política ligada a un flujo fijado;
**no existe hoy** ningún alias KMS de Bakatá (`aws-operational-readiness.md`
línea 52) y la compatibilidad de Ed25519 en KMS **no está verificada** aquí.

### 6.2 Verificador determinista

Programa del repositorio, versionado por SHA, que **recalcula** el digest de la
evidencia, el estado del recibo, el latch, el journal y la solicitud sucesora a
partir de fuentes independientes (CI-3) y **solo entonces** firma (CI-5/CI-7).
Sus vectores de prueba son pruebas offline. Se ejecuta bajo identidad propia y
con lectura mínima.

### 6.3 Observador determinista

Igual que el verificador, con rol de lectura (T-8) y fuentes **ajenas al
adaptador del install** (§4, G-2). Distinto del verificador en clave y en
`signer_id`.

### 6.4 Registro a prueba de manipulación

- **Ledger y cierres de S3 ya existentes** (`dispatch-closeout/*`, ledger con
  `evidence_sha256`, creación única con `If-None-Match`) más la **cadena de
  anclas** del custody (`ledger_seq`, `prev_anchor_sha256`), que ya funciona
  como un registro de transparencia propio.
- **Testigo externo sin infraestructura nueva:** publicar la **cabeza de la
  cadena** (solo un hash) en el historial de Git del repositorio público, de modo
  que la marca temporal la aporta un tercero (GitHub). Detecta reescritura
  posterior; **no** la impide.
- **Rekor interno:** no recomendado. Alojarlo es infraestructura nueva y no
  añade independencia (el mismo propietario lo administraría). **Rekor público**
  (p. ej. mediante atestaciones de GitHub en repositorio público) sería un testigo
  de tercero y gratuito, pero **publica y es permanente**: exige autorización
  expresa, solo hashes, y el código vigente verifica Ed25519 pinneado, no
  Sigstore (`qa-production-promotion.md` línea 257: «no es attestación SLSA/Sigstore»),
  por lo que sería evidencia **complementaria**, no sustituto del rol `observer`.
- **CloudTrail:** la ventana A-12 usa `LookupEvents`; si se quisiera integridad
  de tercero (digests firmados por AWS) hay que **verificar** si algún trail
  tiene validación de integridad de ficheros; no consta en el repositorio.

### 6.5 Revisores automáticos ya existentes

`python scripts/bci.py fast` y `full` (Full CI del SHA exacto), `host_agent_a12.py`
(veredicto de la cuenta de SSM), `systemd-analyze verify`, AWS IAM Access
Analyzer `ValidatePolicy` (BCO-08e) y los análisis estáticos del CI. Son
**revisores mecánicos con identidad propia**: sustituyen la verificación
repetible, no el juicio.

### 6.6 Separación de roles en el tiempo y en la capacidad

- **Ejecuta la automatización (identidad propia y trazable); aprueba el
  propietario.** No ejecuta y firma lo mismo.
- **Enfriamiento** (retardo mínimo entre preparar el acto y firmarlo) y
  **doble lectura del mismo digest** en dos momentos: mitiga error, no
  independencia; se declara como tal.
- Los cambios del verificador, observador, pines y políticas son **actos propios**
  con registro (CI-4).

### 6.7 Reversión por defecto seguro («arrendamiento» del enmascarado)

Propuesta de diseño, **no existe y no está verificada**: el enmascarado de SSM
se concede por **arrendamiento** con temporizador local en el host que
restablece SSM por sí solo al expirar, salvo que el propietario lo renueve. Así,
si el propietario enferma, viaja o pierde el equipo (R-1…R-4 de la enmienda), el
sistema **vuelve a la línea base con SSM**, en lugar de quedar sin ruta de
rescate. Convierte la indisponibilidad en una **degradación segura** y reduce
la necesidad de suplente sin pretender sustituirlo. Debe diseñarse, revisarse y
ensayarse como cualquier cambio; no cubre el daño ocurrido dentro de la ventana.

### 6.8 Declaración honesta en cada acta

Toda acreditación que use estos mecanismos debe llevar: «**independencia de
proceso y de clave; sin revisión humana independiente; el propietario es raíz de
confianza**». No puede titularse «verificada por dos personas».

## 7. Lo que queda irreduciblemente en manos del propietario

| ID | Qué | Riesgo residual | Mitigación (no eliminatoria) |
|---|---|---|---|
| RT-1 | **Raíz de confianza única**: el propietario administra pines, políticas, código del verificador/observador, ledger y flujos | Puede alterar cualquier control; un compromiso de su administración los anula a la vez | Registro con ancla externa (detección); enfriamiento; custodia separada de claves; revisión externa futura |
| RT-2 | **Juicio** sobre `INCIERTO`, suficiencia de la evidencia y representatividad del ensayo | Un criterio erróneo sistemático no lo detecta un servicio | Criterios numéricos cerrados; no bajar umbrales; repetir ante duda |
| RT-3 | **Rendición de cuentas y aceptación de riesgo** (Anexo A) | Nadie más responde; titular, propietario y firmante coinciden | Declaración explícita; acta con salvedad |
| RT-4 | **Disponibilidad** (enfermedad, viaje, pérdida de equipo/clave; R-1…R-9 de la enmienda) | Sin rescate si falla el único humano | Reversión por arrendamiento (§6.7); ventanas solo con disponibilidad declarada |
| RT-5 | **Compromiso de la cuenta de administración** (nube/GitHub/clave) | Control total de verificador, observador, ledger y flujos | MFA, custodia offline, rotación y revocación (custody §3), alertas de cambios de política |
| RT-6 | **Sesgo de autorrevisión**: quien diseñó el control lo revisa | Defectos sistemáticos invisibles | Pruebas negativas, vectores fijos, revisión independiente futura si existe |
| RT-7 | **Pérdida de la clave** del propietario o del verificador | Bloqueo (falla cerrado) o necesidad de rotación sin respaldo humano | Respaldo sellado y umbral por acta (D-E2); procedimiento de rotación ensayado |
| RT-8 | **Obligaciones con terceros** (clientes, procesadores, aseguradoras, normativa) | Pueden exigir revisión humana externa | No evaluadas; verificar antes de enmascarar en PROD |

Cualquiera de RT-1…RT-8 **no se corrige con servicios**; se acepta por escrito o
se resuelve con una segunda persona o un tercero cuando exista.

## 8. Decisiones del propietario que este análisis deja abiertas

| ID | Decisión | Opciones | Recomendación (no vinculante) |
|---|---|---|---|
| DS-1 | ¿Aceptar «control independiente» (CI-1…7) en lugar de «persona» en G-1, G-2 y G-3? | Sí por gate / no | G-2 sí; G-1 y G-3 solo con salvedad declarada |
| DS-2 | D-E3: ¿verificador humano o de servicio? | Humano / servicio / ambos | Servicio **además** de un tercero humano cuando exista |
| DS-3 | Custodia de claves de servicio | Medio separado offline / KMS no exportable | Medio separado; KMS solo si se aprueba el coste |
| DS-4 | Testigo externo | Solo ancla en Git / Rekor público | Ancla en Git; Rekor solo con autorización expresa |
| DS-5 | Arrendamiento del enmascarado (§6.7) | Diseñar y ensayar / no | Diseñar antes de cualquier enmascarado fuera de sandbox |
| DS-6 | Redefinir la separación de G-4 como separación de roles | Sí / no | Sí, con conflicto declarado |
| DS-7 | Alcance | Solo sandbox / también PROD | Solo sandbox; PROD requiere análisis aparte (RT-4, RT-8) |

## 9. Lo que este documento NO hace

- **No ratifica `C8-AMD-1`** ni declara C8, A-12, el broker ni el canal pull
  acreditados; C8 sigue en **NO-GO**.
- No designa ni simula un suplente ni a una segunda persona.
- No modifica contratos, textos, tests ni los demás documentos.
- No crea claves, roles, servicios, recursos, anclas ni registros.
- No verifica en vivo ningún estado (GitHub `production`, CloudTrail, KMS,
  Ed25519 en KMS, validación de integridad de trails).
- No evalúa obligaciones con terceros (RT-8).

## 10. Fuentes y límites

Fuentes en `b75dfb11`: `docs/host-pull-closeout-and-recovery.md` §4.2, §4.3, §5,
§7; `infra/ops-control/release_dual_approval.py` (`verify_dual`, `ROLES`,
propósitos); `infra/ops-control/release_pull_closeout.py`
(`verify_evidence_attestation`); `docs/host-agent-ed25519-custody.md` §3, §5;
`docs/bakata-control-release-pipeline.md` BCO-08e/08g;
`docs/bakata-gen16-extraordinary-succession.md` F3/F10;
`docs/host-agent-operations-runbook.md` línea 843;
`docs/host-agent-signer-accreditation.md` §2.6; `docs/c8-amendment-single-owner.md`;
`docs/c8-accreditation-plan.md`; `docs/broker-unit-and-a12-window.md`;
`docs/aws-operational-readiness.md`; `docs/recovery-ssm-exit-expediente.md`;
`docs/qa-production-promotion.md`. Solo lectura de código y documentos; sin
ejecución. Los IDs (`CI-*`, `G-*`, `RT-*`, `DS-*`, `T-*`, `C-*`, `O-*`) son
nombres de trabajo de este análisis.

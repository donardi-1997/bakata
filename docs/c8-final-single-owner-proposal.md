# Propuesta final: retirada de SSM en PROD con propietario único

**Estado al 2026-12-18: PROPUESTA. No ratificada. C8 sigue en NO-GO y NO está
acreditado.** Este documento no ratifica `C8-AMD-1` ni ningún contrato, no
autoriza ninguna mutación, no declara acreditados C8, A-12, el broker ni el canal
pull, y no ejecutó nada contra AWS/SSM/BAB/BBR. Línea base: commit `4deceefe`.

Premisas: Ardi = propietario (misma persona), empresa de propietario único, sin
personal ni infraestructura adicional. El propietario **acepta DS-1…DS-6 como
principios de diseño, sin ratificar el contrato**, y pide reconsiderar **DS-7**
para una solución **definitiva aplicable a PROD**.

Documentos de partida: `docs/independence-single-owner-analysis.md` (ANÁLISIS),
`docs/c8-single-owner-contract-proposal.md` (PROPUESTA-1: CL-1…CL-8, DS-1…DS-7),
`docs/c8-amendment-single-owner.md` (ENMIENDA: `C8-AMD-1`, GA-*, R-1…R-9) y
`docs/c8-accreditation-plan.md`.

## 0. Determinaciones (resumen)

| # | Determinación |
|---|---|
| 1 | **Las «8 decisiones del propietario» no están enumeradas en ningún documento del repositorio** (solo se cuentan: matriz líneas 37 y 54; verificado en `14be6b07`, `65bdb16c`, `e4bc9184` y `HEAD`). Se **reconstruyen** en §2 desde las fuentes (OD-1…OD-8); la numeración puede no coincidir con la del propietario y debe confirmarse |
| 2 | **DS-7 reconsiderada:** el alcance puede incluir PROD **por etapas y condicionado** (§1.2). Etapa funcional RS-0 (autoridad `SendCommand` cerrada y medida) recomendada; etapa física RS-1 (agente enmascarado) **opcional y no recomendada como parte de la solución definitiva**, por beneficio marginal (§6.3) |
| 3 | **Retirar SSM en PROD NO es viable hoy**, y no por ser propietario único: el canal pull tiene piezas **sin construir o sin acreditar** (§6.2). Es viable **condicionado** a cerrarlas |
| 4 | **Sandbox para AE-1:** ninguna opción local cumple **todas** las propiedades del procedimiento sin infraestructura nueva. La más cercana es un **clon desechable de la distribución WSL Ubuntu-24.04 existente**, válido **solo para AE-1** (inerte). Los ensayos de C8 y A-12 en vivo **necesitan** una instancia Lightsail desechable temporal (justificada en §5.4) |
| 5 | **Recuperación independiente (SSH `/32` + consola Lightsail):** acreditable para fallos de aplicación/despliegue dentro de RTO 60 min; **no acreditable** para fallo del SO/host sin un ensayo de snapshot (§4.4). Ambas rutas comparten modo común: el mismo humano, su equipo y su identidad AWS |
| 6 | **DS-5 (arrendamiento autónomo) sigue «No»** también con PROD en el alcance: se sustituye por un **procedimiento de ausencia** sin código (§6.4) |
| 7 | **SSM y la consola de Lightsail son equivalentes en confianza:** ambos convierten una identidad AWS en acceso root al host. Retirar el agente **sustituye** una ruta por otra; no elimina la ruta «identidad AWS → host» (§6.3) |
| 8 | Lo irreducible sigue siendo RT-1…RT-8; ningún servicio ni procedimiento los elimina (§7) |

## 1. Estado de DS-1…DS-7

### 1.1 DS-1…DS-6 (principios aceptados, contrato sin ratificar)

| DS | Principio aceptado (recomendación definitiva de PROPUESTA-1) | Estado |
|---|---|---|
| DS-1 | «Sí por gate»: G-2 sí; G-1 con salvedad; G-3 solo en lo mecánico | Principio aceptado; **no** ratificado |
| DS-2 | Verificador de servicio ahora; un humano se suma si existe | Ídem |
| DS-3 | Medio separado offline; sin KMS | Ídem |
| DS-4 | Solo ancla en Git; sin Rekor público | Ídem |
| DS-5 | No implementar arrendamiento autónomo | Ídem; **mantenido** (§6.4) |
| DS-6 | Separación de roles con conflicto declarado | Ídem |

«Principio aceptado» significa que el diseño puede avanzar a especificación.
**No** crea claves, pines, roles, programas, textos enmendados ni GO operativo.

### 1.2 DS-7 reconsiderada

| Campo | Contenido |
|---|---|
| **Decisión (texto exacto de `4deceefe`/`9da1aefb`)** | «Alcance.» Opciones: «Solo sandbox / también PROD». Recomendación original: «Solo sandbox; PROD requiere análisis aparte (RT-4, RT-8)» |
| **Recomendación revisada** | **También PROD, por etapas y condicionada:** (a) **RS-0 «retirada funcional»** en PROD como alcance recomendado; (b) **RS-1 «retirada física»** (agente parado y enmascarado, plan §11) como decisión **separada y opcional**; (c) el análisis aparte que pedía la recomendación original queda hecho en §4, §6 y §7 |
| **Justificación** | La razón de retirar SSM es dejar de **depender de una autoridad de invocación de comandos** y su coste (baseline de C7), no la ausencia del agente. RS-0 lo logra con complejidad mínima. RS-1 aporta poco (§6.3) y es la etapa que más agrava RT-4. El «análisis aparte» pedido para PROD ya no es un obstáculo, pero **no convierte PROD en viable hoy** (§6.2) |
| **Coste recurrente** | 0 € de la propuesta. Ahorro potencial: la línea `HybridInvocation` de la baseline de C7, «8006 `SendCommand`/30 d, USD 16,214/30 d (7907 USE1-HybridInvocation)» tal como consta en la matriz (el separador decimal es ambiguo; no se interpreta aquí) |
| **Impacto operativo** | Se habilita una **etapa PROD** del contrato, sin autorizar nada. RS-1 exige además C8 acreditado, procedimiento de ausencia y A-12 final (§6.2) |
| **Qué cambia respecto de PROPUESTA-1** | CL-7.1 («solo sandbox») pasaría a «sandbox; PROD solo por las etapas y condiciones de §6». Sigue siendo una propuesta |

## 2. Las ocho decisiones pendientes del propietario

### 2.1 Qué dicen las fuentes y cómo se reconstruyen

- **Fuente de la cuenta:** `host-agent-pull-dependency-matrix.md` línea 37 (fila
  C8: «8 decisiones del propietario sin respuesta», con «titular/suplente/SSH/RTO;
  ventana y firmas») y línea 54 («**Propietario**: 8 decisiones operativas de la
  ventana viva y autorización para enmascarar SSM (C7/C8)»).
- **No hay enumeración** en esos documentos ni en `docs/accreditation-window-plan.md`
  (`e4bc9184`, rama `ops/accreditation-preparation`, no presente en `HEAD`), cuya
  tabla «Decisiones del propietario pendientes» lista D-E1…D-E7 y D-1…D-18 (25
  acuerdos de diseño, **distintos** de estas ocho).
- **Reconstrucción:** los siete elementos operativos de
  `host-pull-closeout-and-recovery.md` §5 (líneas 298-304: Titular, RTO, Canal,
  Ensayo, Evidencia, Contingencia, Gate) más «ventana y firmas» de la fila C8
  (plan §11 y signer §2.1). El Gate de §5 se trata dentro de OD-1/OD-5; el octavo
  elemento es la **ventana con sus firmas**. La «autorización para enmascarar SSM»
  es **aparte** (§2.3) porque la matriz la separa de las ocho.
- **Aviso:** es una reconstrucción defendible, no un texto del propietario. Debe
  **confirmarse o sustituirse**.

### 2.2 Matriz única OD-1…OD-8

Columnas: «Texto» es la cita literal de la fuente. «Impacto» = intervenciones del
propietario. Todos los costes de dinero son 0 salvo lo indicado.

| ID | Texto (cita literal) | Fuente | Recomendación | Justificación | Coste recurrente | Impacto operativo |
|---|---|---|---|---|---|---|
| **OD-1** Titular y suplente | «Persona con nombre y un suplente, designados por escrito por el propietario; no el firmante del acto A-12 final ni el implementador del cambio. Sin titular y suplente vigentes no hay GO.» | closeout §5, línea 298 | Designar a **Ardi** como titular. **Suplente: no designado**; tratarlo con `C8-AMD-1` (record separado) y DS-6 (separación de roles + conflicto declarado). **No** declarar cumplido el requisito | Con un único humano el suplente no existe; fingirlo sería falso. La enmienda difiere el requisito con aceptación de riesgo explícita | 0 € | Cada acta lleva la declaración CL-6; implementa y ejecuta una identidad de automatización |
| **OD-2** RTO | «Decisión del propietario por escrito antes del ensayo. Propuesta de partida (no vinculante hasta ratificarla): acceso de gestión al host ≤ 30 min desde la alerta y vuelta a SSM o rollback verificado ≤ 60 min.» | closeout §5, línea 299 | Ratificar **RTO 60 min** (acceso ≤30 min como presupuesto interno). Definir el **inicio del reloj**: alerta A-7 o detección del propietario | El valor lo dio el operador. Sin definir el origen del reloj, el RTO no es medible; si nadie recibe la alerta (RT-4) el reloj no arranca | 0 € | Registrar `t_alert`; una decisión escrita |
| **OD-3** Canal independiente | «Al menos uno independiente de SSM, de Roles Anywhere y del Host Agent: SSH con clave en custodia offline o el SSH por navegador de la consola Lightsail con identidad IAM que no dependa de `BakataProdSSMRole`. Se registra qué identidad lo usa, cómo se obtiene la credencial y cómo se revoca. Verificar la IP/puerto/regla del firewall de Lightsail sin abrir más de lo aprobado.» | closeout §5, línea 300 | Ratificar **ambos**: SSH TCP/22 restringido a la IP del propietario `/32` con `LightsailDefaultKey`, **y** consola Lightsail (§4) | El texto exige «al menos uno»; con un humano único, dos rutas dan tolerancia a fallos de ruta (clave/IP vs identidad AWS), aunque no de modo común | 0 € | Verificaciones de §4.5; mantener la regla `/32` al día |
| **OD-4** Ensayo | «(1) Sandbox: con SSM enmascarado, ejecutar por el canal independiente `recover()`, un install y un rollback de dos releases exactas y el `unmask`, midiendo tiempos. (2) PROD, solo lectura y sin cambios: autenticar por el canal independiente, `systemctl is-active/is-enabled` de la unidad SSM, `readlink -e /srv/bakata/current`, lectura del journal, y registrar tiempo hasta acceso. Repetir si cambia titular, clave o regla.» | closeout §5, línea 301 | Ratificar los dos ensayos. El (1) exige una **instancia Lightsail desechable** (§5.4). El (2) es de solo lectura sobre PROD | Sin ensayo no hay evidencia; el firewall de Lightsail solo puede ensayarse en una instancia Lightsail | **Instancia desechable por horas** (importe no verificado) | Un ensayo por cambio de titular, clave o regla |
| **OD-5** Evidencia y acta | «Acta firmada por titular y propietario con: fecha/UTC, identidad usada, huella de la clave, tiempos medidos frente al RTO, comandos ejecutados y salidas saneadas, resultado PASS/FAIL, y revocación/rotación de la credencial de ensayo.» | closeout §5, línea 302 | Ratificar con **tres desviaciones declaradas**: sin suplente; clave persistente (no de ensayo); titular = propietario (firma en dos capacidades) | La letra de §5 presupone dos firmantes y una credencial de ensayo; ninguna aplica | 0 € | Una acta por acreditación; plantilla ENMIENDA Anexo B |
| **OD-6** Contingencia | «`systemctl unmask`/`start` de la unidad SSM resuelta, por el canal independiente, con GO de contingencia; la autoridad `SendCommand` permanece cerrada.» | closeout §5, línea 303 | Ratificar. Definir **quién da el GO de contingencia** (el propietario) y cuándo se **reabre** `SendCommand` (solo por decisión separada) | Con un humano único el GO de contingencia es del propietario; no debe quedar ambiguo | 0 € | Registrar cada reposición con hora y motivo |
| **OD-7** Ventana y alcance | «Autorizar la unidad real de SSM resuelta por `systemctl list-unit-files '*ssm*'` (incluida variante Snap si aplica), ventana UTC, negativos fuera del intervalo, y criterios de rescate. No desregistrar el nodo ni quitar roles o documentos de emergencia.» Además, signer §2.1 (líneas 678-681): «Pre-classificar y firmar **antes** de abrir: el `mi-*` del sandbox y los `mi-*` ajenos excluibles, las identidades asumidas esperadas […], el `operation_id` de observación, su `sequence` y los VersionId iniciales de slot/claims/receipts.» | `e4bc9184:docs/accreditation-window-plan.md` §11; signer §2.1 | Ratificar el alcance **sandbox** (ventana A-12) ya; para PROD, solo **RS-1** y tras §6.2. Mantener «no desregistrar el nodo ni quitar roles/documentos de emergencia» | Conserva la reversibilidad: el nodo y los documentos permiten reponer SSM por la contingencia | 0 € | Preclasificación y firma previas a cada ventana |
| **OD-8** Firmas | «`ventana y firmas`» (matriz, fila C8) y los textos «tabla §2.5 firmada por persona distinta de quien ejecutó» (signer líneas 919-920) y «dos aprobaciones Ed25519 de personas distintas» (closeout línea 220) | matriz línea 37; signer §2.6; closeout §4.2 | Ratificar el mecanismo **CL-1** (control independiente) para G-1/G-2, con la **salvedad CL-6**, y la firma de responsabilidad del propietario como única humana (CL-5) | Es la decisión que DS-1/DS-2 convierten en diseño; es el límite entre lo sustituible y lo irreducible | 0 € | Una firma humana por acta; las de servicio las produce su programa |

### 2.3 Decisión aparte (no cuenta entre las ocho)

| ID | Texto | Fuente | Recomendación |
|---|---|---|---|
| **AUT** Autorizar el enmascarado | «autorización para enmascarar SSM (C7/C8)» | matriz línea 54 | **Diferir.** Autorizar RS-0 antes; RS-1 solo si se cumplen todas las condiciones de §6.2 y por acto propio |

### 2.4 Qué NO son las ocho

Los 25 acuerdos D-E1…D-E7 y D-1…D-18 de `e4bc9184` son de **diseño del broker y de
Ed25519** (C2/C3/C6), con otros propietarios de decisión, y no se resuelven aquí.
Varios (D-E3, D-E2, D-E6) se tocan por DS-2, DS-3 y DS-4 de PROPUESTA-1.

## 3. Clasificación de controles

**Imprescindible** = cambiarlo exige cambiar el contrato, el código o su SHA.
**Modificable** = es configuración o procedimiento que el propietario puede
ajustar sin cambiar el contrato (siempre con registro).

### 3.1 Controles imprescindibles

| ID | Control | Dónde se impone | Por qué no se modifica sin cambiar contrato |
|---|---|---|---|
| IM-1 | Aprobación `owner` Ed25519 en toda mutación; pines **fuera del dossier** | `release_dual_approval.py`; custody §3 | Es la autoridad final (CL-5); cambiarla es cambiar el modelo |
| IM-2 | Fallo cerrado; el actor no fuerza la firma del servicio | CI-5, CI-7 (PROPUESTA-1) | Sin esto el servicio no aporta independencia |
| IM-3 | Claim y recibo create-only (`If-None-Match`, AES256), una ejecución por identidad | runbook §4 punto 1; `host_agent_session_policy.py` | Barrera anti-replay |
| IM-4 | `Policy` exacta por operación, TTL ≤900 s, sin fallback a SSO/SSM/IMDS | runbook §4 puntos 1-2; signer §1 | Si falta el proveedor el ejecutor bloquea `session-policy-unavailable` |
| IM-5 | Usuarios `bakata-poller`/`bakata-executor`/stage separados, sin grupos suplementarios | runbook §2.3; units | Separación de custodia |
| IM-6 | A-12: SSM `inactive`+`masked` toda la ventana, >900 s, ≥2 ciclos, CloudTrail 0 en `ssm` y `ssmmessages`, dos exportaciones idénticas | signer §2.3-§2.5; `host_agent_a12.py` | Es la medición que da sentido a la prueba |
| IM-7 | Negativos A-5 **fuera** de `[T_MASK, T_CLOSE]` | signer §2 | Contaminarían el conteo |
| IM-8 | `bci fast` en iteración y Full CI del SHA exacto antes de integrar/desplegar | `AGENTS.md` | Regla del repositorio |
| IM-9 | Acreditación **por alcance**; FAIL o INCIERTO = no acreditado | runbook §3.6 | Evita herencia de PASS |
| IM-10 | RTO ratificado antes del ensayo; canal independiente de SSM/RA/Host Agent; acta con evidencia | closeout §5 | Es C8 |
| IM-11 | Autoridad `SendCommand` cerrada durante la contingencia | closeout §5 | Evita volver a la dependencia |
| IM-12 | El estado local `/var/lib/bakata/host-agent*` no se borra; rollback ≠ reenvío; el latch no se resetea | runbook §2.7; closeout §4.3 | Evidencia y anti-replay |
| IM-13 | Sin secretos, claves ni datos reales en Git | `AGENTS.md` | Regla del repositorio |
| IM-14 | Texto «personas distintas»/«suplente»: **vigente hasta enmienda ratificada** | closeout líneas 220, 257, 275, 298 | Solo la enmienda lo sustituye (CL-8) |
| IM-15 | Ensayo de rescate con **dos releases exactas** | closeout §5 línea 301 | Es la evidencia de recuperación |

### 3.2 Requisitos internos modificables

| ID | Requisito | Hoy | Quién/cómo se modifica | Nota |
|---|---|---|---|---|
| MO-1 | Presupuestos de tiempo de las fases (`T_OPEN`+15 min, etc.) | Propuestos (`broker-unit-and-a12-window.md` §2.4.A) | Propietario, en el acto | Los marcados «fijo» no |
| MO-2 | Vigencia 90 d, enfriamiento 24 h, verificación de custodia anual | Propuestas | Propietario, al ratificar | — |
| MO-3 | Elegir SSH, consola o ambos | §5 pide «al menos uno» | Propietario | Se recomienda **ambos** |
| MO-4 | Presupuesto de acceso 30 min y total 60 | «Propuesta no vinculante» (§5) | Propietario | Fijar con OD-2 |
| MO-5 | **Dónde** se aloja el sandbox | Runbook §2.0.3: «VM Linux desechable tipo Lightsail» | Enmienda de procedimiento | §5 |
| MO-6 | «Cuenta propia» del sandbox | «el entorno aislado que designe A3» (runbook §2.0.1) | Designación del propietario | Aislamiento compensatorio |
| MO-7 | Ensayar `stage` | Bloqueado hasta cerrar su revisión (§3.7) | Cierre de la revisión | Opcional en A-12 |
| MO-8 | Forma del testigo en Git (commit, tag, fichero) | Propuesta CL-3 | Propietario | Solo hashes |
| MO-9 | Cadencia del ancla (a demanda, `max_anchor_age` ≤7 d) | custody §6 | A la baja, el propietario; al alza, cambio de contrato | — |
| MO-10 | Formato de acta/JSON | Ilustrativo | Propietario | No son esquemas del repo |
| MO-11 | Procedimiento de ausencia (§6.4) | Propuesto | Propietario | Sustituye el arrendamiento |
| MO-12 | **Cuándo** y **si** se ejecuta RS-1 (enmascarado físico) | Decisión separada | Propietario | §6 |
| MO-13 | Retención y lugar del expediente privado | — | Propietario | Fuera de Git |

## 4. Recuperación independiente con recursos existentes

### 4.1 Qué se evalúa

| Ruta | Recurso existente | Dependencias |
|---|---|---|
| **SSH directo** | Instancia Lightsail `bakata-prod-4gb`; regla de firewall TCP/22 con origen = IP del propietario `/32`; clave `LightsailDefaultKey`; `sshd` del host | Clave, IP de origen, equipo del propietario, `sshd` y red del host |
| **Consola Lightsail** | Consola web de AWS Lightsail con identidad IAM del propietario que no depende de `BakataProdSSMRole` | Identidad AWS (MFA/SSO/cuenta), plano de control de Lightsail; para el shell de navegador, `sshd` y la regla del puerto 22 |

La consola tiene **dos funciones distintas** que no deben confundirse:

1. **Shell en el navegador:** depende del `sshd` del host y de que la regla del
   puerto 22 admita el cliente del navegador. **A verificar, no afirmado:** con
   una regla estrictamente `/32` puede no conectar; admitir el cliente de
   navegador **ensancha** la regla más allá del `/32`.
2. **Acciones del plano de control:** editar la regla de firewall, reiniciar,
   parar/arrancar y operar sobre snapshots. **No dependen del `sshd` ni del SO**
   del host. Es la única ruta que sirve si el SO está muerto (§4.4).

### 4.2 Fallos de modo común

| ID | Fallo | Efecto en SSH | Efecto en consola | Observación |
|---|---|---|---|---|
| CM-1 | Propietario no disponible | Falla | Falla | **Nadie actúa**; ninguna ruta lo cubre (RT-4) |
| CM-2 | Pérdida/robo/fallo del equipo | Falla (clave y sesión) | Falla si la sesión AWS vivía solo ahí | Copia offline de la clave (DS-3); recuperación de cuenta AWS |
| CM-3 | Clave `LightsailDefaultKey` perdida o comprometida | Falla / **acceso ajeno** | Sin efecto directo | Alcance de la clave por defecto **a verificar** (puede estar autorizada en otras instancias) |
| CM-4 | La IP de origen cambia | **Falla** | La consola repara la regla | La reparación exige identidad AWS |
| CM-5 | Identidad AWS no disponible (MFA, SSO, cuenta) | Funciona si la IP es válida | **Falla** | SSH y consola son **complementarias** en este caso |
| CM-6 | Plano de control de Lightsail o región degradados | Funciona (plano de datos) | Falla | No se pueden editar reglas |
| CM-7 | `sshd` caído, SO colgado, disco lleno, red del host | **Falla** | El shell falla; el plano de control puede reiniciar/restaurar | **No ensayado**: fuera del RTO acreditable (§4.4) |
| CM-8 | La regla `/32` y el cliente de navegador | — | Posible incompatibilidad | Resultado a registrar en el ensayo |
| CM-9 | Un solo dispositivo para SSH y para administrar AWS | Mismo punto de fallo | Mismo punto de fallo | Declarado (RT-1/RT-4) |
| CM-10 | Compromiso de la identidad AWS del propietario (RT-5) | El atacante puede cambiar la regla | El atacante obtiene shell o restaura | La ruta «identidad AWS → host» **existe con o sin SSM** (§6.3) |
| CM-11 | Usuario sin `sudo` sin TTY o `sshd` con política distinta | Falla `recover()` | — | Verificar en el ensayo |
| CM-12 | Reloj de la estación o del host desviado | Puede romper firmas y marcas | Ídem | A-3 (≤5 s) |

### 4.3 RTO de 60 minutos

| Tramo | Presupuesto (propuesta) | Qué lo cubre |
|---|---|---|
| Alerta → acceso | ≤ 30 min | SSH `/32` o consola; CM-4/CM-5 los alargan |
| Acceso → recuperación (`recover()`, rollback, `unmask`) | ≤ 30 min | Procedimiento de closeout §4.3 |
| Total | **≤ 60 min** | Marcas UTC (`t_alert`, `t_access`, `t_recovered`) |

El RTO se mide desde `t_alert` (OD-2). **Solo es válido** para fallos en los que
el host responde (aplicación, despliegue, journal, puntero). Para CM-1 y CM-7
**no hay RTO acreditable**.

### 4.4 Qué queda fuera del RTO acreditable (sin infraestructura nueva)

- **Fallo del SO o del disco del host** y restauración por snapshot del proveedor:
  el repositorio no documenta un ensayo ni la existencia/frecuencia de snapshots de
  Lightsail para `bakata-prod-4gb`. Se declara **riesgo residual no cubierto**. Si
  el propietario quiere acreditarlo, hay que ensayar snapshot/restauración en una
  instancia desechable (§5.4); **no se incluye por defecto**.
- **Propietario no disponible** (CM-1).

### 4.5 Evidencia que acredita (y qué no)

| ID | Evidencia | PASS | FAIL |
|---|---|---|---|
| RC-1 | Lectura fresca de la regla de firewall | TCP/22 con origen `/32` exacto; sin `0.0.0.0/0` ni `::/0`; sin reglas ampliadas | Cualquier ampliación, o lectura no fresca |
| RC-2 | Huella y custodia de la clave | Huella = la autorizada en el host; copia offline registrada | Huella distinta o custodia no probada |
| RC-3 | Login SSH real como usuario no-SSM | Salida de solo lectura capturada; `t_ssh` medido | No conecta o usa SSM |
| RC-4 | Consola: shell y plano de control | Resultado **registrado** (conecta o no con regla `/32`); edición de regla y reinicio de **la instancia desechable** operativos | Dependencia de `BakataProdSSMRole` |
| RC-5 | Bloqueo y restauración de acceso (en instancia **desechable**, nunca en PROD) | Se restablece por el plano de control y se repite RC-3 | Solo se restablece con SSM |
| RC-6 | `recover()`, install y rollback de dos releases exactas por SSH con SSM enmascarado | Dentro del RTO, estado comercial verificado | RTO excedido o journal ambiguo |
| RC-7 | Ensayo PROD **solo lectura** por SSH (y consola si procede) | `is-active/is-enabled` de SSM, `readlink -e /srv/bakata/current`, tiempo de acceso; **sin cambios** | Cualquier escritura |
| RC-8 | Acta con CL-6 y desviaciones declaradas | Firmada por el propietario | Sin firma o sin declaración |
| RC-9 | Registro de revocación/rotación de la clave si hubo exposición | Presente | Exposición sin rotación |

Esta evidencia acredita **solo** el canal de recuperación para fallos con host
operativo. No acredita el canal pull, A-12, la recuperación por snapshot ni la
disponibilidad humana.

## 5. Sandbox disponible para AE-1

### 5.1 Requisito del procedimiento

Fuentes: `broker-unit-and-a12-window.md` §1.1 («Solo un **sandbox Linux
desechable** con cuenta, host, bucket, artefacto, versiones y ventana propios»,
runbook §2.0, plan §7) y §4.1 (AE-1 «inerte», sin AWS/SSM/PROD). Runbook §2.0.3:
«Sandbox = VM Linux desechable tipo Lightsail, sin tráfico PROD, snapshot previo.
Nunca el host `bakata-prod-4gb` productivo». Runbook §2.0.1: crear roles en la
cuenta real para un sandbox exige el entorno aislado que designe A3.

Propiedades a comprobar:

| ID | Propiedad |
|---|---|
| P-1 | **Host** Linux con `systemd` real (`systemd-analyze verify`, `.path`, `AF_UNIX`, `SO_PEERCRED`, usuarios y modos reales) |
| P-2 | Desechable con **snapshot previo** |
| P-3 | **Sin tráfico PROD**; nunca `bakata-prod-4gb` |
| P-4 | **Artefacto** construido solo desde el SHA exacto (paquete reproducible) |
| P-5 | **Versiones** fijadas (Python, `boto3`, `cryptography`, helper) |
| P-6 | **Ventana** propia |
| P-7 | **Cuenta** propia / entorno aislado (para bloques AWS) |
| P-8 | **Bucket** propio (para bloques AWS) |
| P-9 | Root disponible; reloj sincronizado (A-3) |

AE-1 es **inerte**: no toca AWS. Por tanto P-7 y P-8 **no se ejercen en AE-1**;
sí se ejercen desde AE-S (smoke de identidad), AE-2…AE-5 y el ensayo de C8.

### 5.2 Observación del entorno local (2026-12-18, solo lectura)

| Observación | Valor |
|---|---|
| Distribuciones WSL | `Ubuntu-24.04` en ejecución (WSL 2) y `docker-desktop` |
| Ubuntu | 24.04.5 LTS; `/etc/wsl.conf` con `[boot] systemd=true`; **PID 1 = `systemd`** |
| Herramientas | `systemctl` y `systemd-analyze` presentes; Python 3.12.3; usuario por defecto **no root** (uid 1000) |
| Docker | Cliente Docker presente; la distribución `docker-desktop` de WSL figura en ejecución (no se invocó Docker) |
| **No comprobado** | `sudo`/root, chrony, soporte de espacios de nombres para las directivas de endurecimiento de las units, agente SSM, snapshot (`wsl --export`) |

La distribución `Ubuntu-24.04` está **compartida** con otros agentes y worktrees
(`docs/developer-toolkit.md`, `AGENTS.md`): no se debe usar directamente ni
reiniciar WSL/Docker.

### 5.3 Opciones evaluadas

| Opción | P-1 systemd real | P-2 desechable+snapshot | P-3 sin PROD | P-4/P-5/P-6 | P-7 cuenta | P-8 bucket | ¿Infra nueva? | Veredicto |
|---|---|---|---|---|---|---|---|---|
| **O1 WSL `Ubuntu-24.04` compartida** | Sí (observado) | No (compartida) | Sí | Sí | No ejerce | No ejerce | No | **Descartada**: no es desechable ni aislada |
| **O1b Clon desechable de esa distribución** (`wsl --export`/`--import`, proceso propio) | Sí (heredado; **a verificar** root y espacios de nombres) | **Sí** (el `export` es el snapshot previo) | Sí | Sí | No ejerce | No ejerce | **No** (recurso local existente) | **La más cercana. Válida solo para AE-1** |
| **O2 Contenedor Docker** | **No por defecto** (`systemd` en contenedor exige configuración y privilegios) | Sí | Sí | Sí | No | No | No | **Descartada** para units: fidelidad insuficiente. Los *sandboxes* de `dev_sandbox.py` son Compose de WordPress/Control, **no** hosts con units |
| **O3 VM local (Hyper-V u otra)** | Sí | Sí | Sí | Sí | No | No | **No verificado** que exista; requiere una imagen | Alternativa a O1b si se prefiere un kernel propio; **no verificada** |
| **O4 `FakeS3` de los E2E** | **No es un host** | — | Sí | — | No | **Sí, en memoria** (versionado, `If-None-Match`/`If-Match`, ACK perdido) | No | **Descartada como sandbox**: es un doble de contrato offline (`test_bci_host_pull_e2e.py`); sin IAM, `Deny`, Roles Anywhere ni `systemd` |
| **O5 Instancia Lightsail desechable** | Sí | Sí (snapshot) | Sí | Sí | Parcial (misma cuenta o nueva) | Requiere bucket aislado | **Sí** (coste por horas) | Cumple el texto del runbook, pero es infraestructura nueva |

### 5.4 Conclusión

1. **Ninguna opción cumple todas las propiedades del procedimiento sin
   infraestructura nueva.** Lo que falla sin infra nueva es P-7/P-8 (cuenta y
   bucket) para los bloques con AWS, y «tipo Lightsail» para el firewall.
2. **Para AE-1 (inerte) la opción más cercana es O1b.** Cubre P-1…P-6 y P-9
   (salvo root/chrony, **a verificar**). No ejerce P-7/P-8 porque AE-1 no usa AWS.
   El resultado acredita **solo** «unidades instaladas e inertes en ese entorno»;
   **no** equivale a un host Lightsail ni a A-2.
3. **Para AE-S, AE-2…AE-5 y el ensayo de C8 hace falta algo nuevo, justificado:**
   - **Una instancia Lightsail desechable temporal** (por horas, destruida al
     cerrar): es el **único** modo de ensayar la regla de firewall `/32`, el
     bloqueo y la restauración (RC-4, RC-5), el enmascarado de un agente SSM
     registrado y, opcionalmente, snapshot/restauración. WSL no tiene firewall de
     Lightsail.
   - **Un aislamiento AWS para el sandbox** (bucket y roles propios en la cuenta
     existente) o una cuenta nueva. Mientras solo exista la cuenta real, «cuenta
     propia» es MO-6: se sustituye por **aislamiento compensatorio** (bucket
     propio, roles propios con `Deny`, sin acceso a recursos PROD). Es un
     riesgo explícito (RT-1/RT-5: el sandbox comparte la raíz administrativa).
4. **Necesidad justificada de lo nuevo:** sin la instancia desechable, C8 solo
   puede acreditarse con ensayos sobre PROD, y el bloqueo deliberado del acceso
   (RC-5) **no debe hacerse en PROD**. No se proponen otros mecanismos.

## 6. Propuesta contractual final: retirada de SSM en PROD

### 6.1 Viabilidad técnica, elemento por elemento

| Elemento | ¿Viable? | Condición | Observación |
|---|---|---|---|
| **RS-0 Retirada funcional** (autoridad `SendCommand` cerrada, medida, sin invocaciones) | **Sí, condicionada. No hoy** | Cerrar los puntos de §6.2 | Es lo que consigue el objetivo de «no depender de SSM» |
| **RS-1 Retirada física** (agente parado y enmascarado) | Sí como acto; **no recomendada** como parte de la solución definitiva | C8 acreditado, A-12 PASS, procedimiento de ausencia, RT-8 declarado | Beneficio marginal (§6.3) |
| Recuperación independiente con host operativo (RTO 60 min) | **Sí**, ensayable | §4.5 con instancia desechable | Sin RTO para CM-1/CM-7 |
| Recuperación por snapshot ante fallo del SO | **No acreditada** | Ensayo en instancia desechable | Fuera del alcance recomendado |
| Independencia por servicios (G-1, G-2, parte de G-3) | **Parcial** | CL-1 implementado y probado | Sin independencia de voluntad |
| Cumplir **literalmente** «suplente» y «personas distintas» | **No viable** | — | Solo por enmienda; la enmienda **no** los cumple |
| Observación **independiente** del estado interno del host | **Parcial** | Ver abajo | |
| «Sin infraestructura adicional» | **Sí para RS-0 y AE-1; no del todo para los ensayos de C8/A-12** | Instancia desechable justificada (§5.4) | |

Sobre la observación independiente: la evidencia de closeout incluye
`installation_marker`, `current_release`, `observed_at` y `observer` (campos de
`release_pull_closeout`). Obtener el estado interno del host sin SSM exige un
**acceso de lectura al host**. Con TCP/22 restringido a la IP del propietario, el
observador solo puede correr desde el equipo del propietario: su independencia
es de **identidad y de clave, no de lugar**. Un acceso dedicado de solo lectura
(clave SSH con comando fijo) sería un **mecanismo nuevo**; no se propone sin
decisión expresa y justificación.

### 6.2 Qué falta para que sea viable (no relacionado con ser propietario único)

| Pieza abierta | Fuente |
|---|---|
| El adaptador productivo de despacho/closeout **no existe**: `PullDispatchLatch` y `bakata_ops_closeout.py pull` no están conectados a ningún workflow | closeout §7.3 |
| El Host no llama `recover()` y **ninguna herramienta limpia** un journal `reconciliation-required` (solo procedimiento manual con acta) | closeout §4.3, §7.2 |
| `release_host_pull._require_pull_grant` solo acepta el grant Gen16: el sucesor de un rollback se reserva pero **no es instalable** | closeout §7.5 |
| La creación inicial del ledger es **imposible** con las guardas de bucket propuestas | closeout §7.7 |
| `BakataControlProductionCloseout` confía hoy en el SSO CodexAdmin: debe sustituirse por el broker antes de usar el cierre pull | closeout §6 |
| IAM, guardas y plantilla de storage necesitan el delta de closeout (otro alcance) | closeout §7.4 |
| La reserva no lleva `transport`: la exclusión de SSM sigue siendo control operativo | closeout §3, §7.1 |
| Broker STS: dictamen independiente **detenido por el propietario**; D-1, D-4, D-9, D-11, D-13, D-15, D-17, D-18 pendientes | matriz fila C2 |
| PKI, helper, perfiles y claves Ed25519 **no aprovisionados**; sandbox **no designado** | matriz C3, C6, C9; expediente |
| Entorno GitHub `production`: required reviewers/prevent self-review «HOY AUSENTE» según el expediente (BCO-08e lo da por capturado: **inconsistente**) | expediente línea 258; BCO-08e |
| A-0…A-12 en PASS, Full CI del SHA exacto, revisión independiente y **piloto de 7 días** | runbook §3.6 |
| C8 sin acreditar; las 8 decisiones sin respuesta; RT-8 sin evaluar | matriz C8 |

Mientras estos puntos estén abiertos, **la retirada de SSM en PROD no es
viable**, sea cual sea el contrato que se firme.

### 6.3 Por qué RS-1 aporta poco y RS-0 es la solución

- La **autoridad de invocación** es lo que se retira: coste (baseline de C7),
  superficie de automatización y dependencia de AWS para operar.
- El **agente enmascarado** no elimina la ruta «identidad AWS → root en el host»:
  la consola de Lightsail (shell de navegador, edición de la regla, claves) la
  conserva. SSM y consola son **equivalentes en confianza**. En caso de
  compromiso de la identidad AWS del propietario (RT-5) RS-1 no cambia el
  resultado.
- RS-1 **agrava RT-4**: con el agente enmascarado y un único humano, la
  indisponibilidad del propietario deja el host sin la ruta que más cubre CM-3/CM-4
  (SSM no depende de clave ni IP).
- Plan §11 conserva el nodo, los roles y los documentos de emergencia
  precisamente para revertir RS-1.

### 6.4 Procedimiento de ausencia (sustituye al arrendamiento; DS-5 = «No»)

Con PROD en el alcance, el arrendamiento autónomo **sigue siendo evitable**: reabrir
un canal que nadie va a usar no rescata nada, y el beneficio de «el propietario
vuelve sin clave o IP» lo cubre la consola o no haber enmascarado.

Si el propietario ejecuta alguna vez RS-1, la mitigación es **procedimental**, sin
código:

1. **Ausencia prevista** de más de ⟨X horas⟩ (viaje, intervención): antes de irse,
   reponer SSM (`unmask`/`start`) por el canal independiente, o **aceptar por
   escrito** el riesgo de estar sin rescate, con fecha.
2. **A la vuelta**, volver a enmascarar solo si se cumple la comprobación RC-1/RC-3
   y se registra.
3. **Ausencia imprevista** (enfermedad, pérdida de equipo): **no hay mitigación**;
   es RT-4 y queda aceptada.

### 6.5 Cláusulas propuestas (CF-1…CF-10)

> **CF-1 Definiciones.** *Retirada funcional (RS-0)*: ningún principal humano ni
> automatizado posee `ssm:SendCommand` sobre el nodo PROD (comprobado por lectura
> de IAM y prueba negativa **fuera** de ventana), toda operación de release usa el
> canal pull aprobado, y la medición C7 muestra 0 invocaciones de `SendCommand` en
> el periodo que fije el acto. *Retirada física (RS-1)*: además, el agente de SSM
> está parado y enmascarado (plan §11).
>
> **CF-2 Etapas.** RS-0 y RS-1 son **actos distintos** con autorización propia.
> RS-1 no es parte obligatoria del contrato.
>
> **CF-3 Precondiciones de RS-0.** Todas las de §6.2 cerradas con su evidencia;
> acreditación del canal pull **por alcance install** (runbook §3.6, incluido el
> piloto de 7 días); Full CI del SHA exacto; los servicios de CL-1 implementados y
> probados; aceptación del riesgo vigente (CL-4).
>
> **CF-4 Precondiciones adicionales de RS-1.** C8 acreditado con acta y enmienda
> ratificada; A-12 de sandbox en PASS; A-12 final de PROD conforme al plan §11 por
> el canal independiente; procedimiento de ausencia aceptado (§6.4); RT-8
> declarado; RTO vigente.
>
> **CF-5 Recuperación independiente.** SSH TCP/22 restringido a la IP del
> propietario `/32` con la clave que se registre, y consola de Lightsail, ambas
> independientes de SSM, Roles Anywhere y Host Agent; RTO 60 min medido desde
> `t_alert`; evidencia RC-1…RC-9.
>
> **CF-6 Independencia técnica y responsabilidad.** Rigen CL-1…CL-6 de PROPUESTA-1
> tal como se ratifiquen: servicios verificador/observador deterministas con
> identidades y custodias separadas, testigo en Git, reconocimiento de la ausencia
> de suplente y de RT-1…RT-8, autorización final del propietario y declaración
> obligatoria en las actas.
>
> **CF-7 Reversibilidad.** La reposición de SSM es siempre posible por el canal
> independiente con GO de contingencia del propietario (OD-6); el nodo, los roles y
> los documentos de emergencia se conservan; reabrir `SendCommand` es una decisión
> aparte.
>
> **CF-8 Ámbito.** Sandbox y PROD **por etapas** (RS-0, RS-1). Un GO de sandbox no
> se traslada a PROD.
>
> **CF-9 Vigencia.** Caduca a los ⟨N⟩ días (propuesta 90) y se invalida y repite el
> ensayo si cambia titular, clave, regla de firewall, IP, host, programa de un
> servicio, pines o la protección de `main`.
>
> **CF-10 Límites.** Este contrato no acredita C8, A-12, el broker ni el canal
> pull, no cumple el requisito de suplente, no sustituye juicio ni
> responsabilidad, y no cubre fallos del SO del host ni la indisponibilidad del
> propietario.

### 6.6 Evidencia para retirar (resumen)

| Etapa | Evidencia |
|---|---|
| Sandbox | AE-1 (O1b); AE-S; ventana A-12 completa con CloudTrail 0 y acta; RC-4…RC-6 en instancia desechable |
| PROD RS-0 | Lectura de IAM + prueba negativa fuera de ventana; medición C7 con la baseline; acreditación install por alcance; acta CL-6 |
| PROD RS-1 | Lo anterior + RC-7 + A-12 final PROD (plan §11) con `host_agent_a12.py` y dos exportaciones idénticas + procedimiento de ausencia aceptado |

## 7. Riesgos residuales explícitos

| ID | Riesgo | Se mantiene tras esta propuesta |
|---|---|---|
| RT-1 | Raíz de confianza única | Sí |
| RT-2 | Juicio sobre `INCIERTO` y suficiencia | Sí |
| RT-3 | Rendición de cuentas concentrada | Sí |
| RT-4 | Indisponibilidad del propietario: **ninguna ruta rescata sin un actor** | Sí (CM-1) |
| RT-5 | Compromiso de la identidad AWS: la ruta consola/SSM al host persiste | Sí (CM-10) |
| RT-6 | Sesgo de autorrevisión | Sí |
| RT-7 | Pérdida de clave | Sí; falla cerrado |
| RT-8 | Obligaciones con terceros **no evaluadas** | Sí; condición de RS-1 |
| NR-1 | Fallo del SO/disco del host sin ensayo de snapshot | Sí (CM-7) |
| NR-2 | Beneficio marginal de RS-1 y mayor exposición a RT-4 | Si se ejecuta RS-1 |
| NR-3 | Un solo dispositivo y una sola identidad para SSH y consola | Sí (CM-9) |
| NR-4 | Sandbox sin cuenta propia: comparte la raíz administrativa | Mientras no haya cuenta propia |
| NR-5 | Alcance de `LightsailDefaultKey` desconocido | Hasta verificarlo |

**Qué no es viable y no se maquilla:** no hay manera de cumplir «suplente» ni
«personas distintas» con un propietario único; no hay RTO si el propietario no
está o si el host no responde; y retirar SSM en PROD **hoy** no es viable por el
estado del canal pull.

## 8. Autorizaciones y mutaciones (separadas; ninguna incluida)

| Mutación | Qué haría | Condición previa |
|---|---|---|
| M-A Clon desechable de WSL para AE-1 | `export`/`import` local, instalación inerte, retirada | Autorización AE-1; verificar root |
| M-B Instancia Lightsail desechable | Crear, ensayar, destruir | Justificación §5.4; coste por horas |
| M-C Aislamiento AWS del sandbox | Bucket y roles propios (o cuenta) | AE-P; designación del propietario |
| M-D Ceremonia de claves, pines, rol de solo lectura, programas, testigo, enmiendas | M-1…M-6 de PROPUESTA-1 | Ratificación de los grupos de PROPUESTA-1 |
| M-E Ensayos C8 y ventana A-12 de sandbox | AE-2…AE-6a | M-A…M-D, `C8-AMD-1`, OD-1…OD-8 |
| M-F RS-0 en PROD | Cierre y medición de `SendCommand` | §6.2 cerrado; acreditación install |
| M-G RS-1 en PROD | Parar y enmascarar el agente | CF-4 completo; acto propio |

Cada una exige su registro de acto (SHA, intervalo UTC, alcance, rollback) y
**no** queda cubierta por ratificar principios ni por este documento.

## 9. Qué decide el propietario ahora

1. **Confirmar o sustituir** la reconstrucción OD-1…OD-8 (§2).
2. **DS-7:** aceptar «PROD por etapas» (RS-0 recomendada, RS-1 opcional) o
   mantener «solo sandbox».
3. **DS-5:** confirmar «No» (procedimiento de ausencia).
4. **Sandbox:** aceptar O1b para AE-1 y decidir si se justifica la instancia
   Lightsail desechable (M-B) y el aislamiento AWS (M-C).
5. **OD-3:** confirmar SSH `/32` + consola y asignar las verificaciones de §4.5,
   en especial el comportamiento del cliente de navegador con la regla `/32` y el
   alcance de `LightsailDefaultKey`.
6. **RT-8:** declarar o evaluar las obligaciones con terceros.

## 10. Qué NO hace este documento

- No ratifica ni modifica ningún contrato; no cumple el requisito de suplente.
- No declara C8, A-12, el broker ni el canal pull acreditados.
- No crea instancias, claves, roles, pines, snapshots, clones de WSL ni commits de
  enmienda; no ejecuta nada contra AWS, SSM ni la red.
- No verifica en vivo: la regla de firewall, el alcance de la clave por defecto,
  el comportamiento del cliente de navegador con `/32`, snapshots de Lightsail,
  `sudo`/root en WSL, soporte de espacios de nombres, KMS ni el estado de GitHub.
- No interpreta la cifra de coste de C7 (separador decimal ambiguo).
- No modifica ningún otro fichero.

## 11. Fuentes y límites

Fuentes en `4deceefe`: `docs/host-agent-pull-dependency-matrix.md` (C2, C3, C6,
C7, C8, C9; líneas 36-38, 45, 54);
`docs/host-pull-closeout-and-recovery.md` (§3, §4.2, §4.3, §5 líneas 296-304, §6,
§7); `docs/host-agent-operations-runbook.md` (§2.0, §2.3, §2.7, §3.6, §4);
`docs/host-agent-signer-accreditation.md` (§2.1-§2.6, líneas 678-681, 919-920);
`docs/host-agent-ed25519-custody.md` (§3, §5, §6);
`docs/recovery-ssm-exit-expediente.md` (líneas 243-258);
`docs/bakata-control-release-pipeline.md` (BCO-08e, BCO-08g);
`docs/developer-toolkit.md`; `scripts/test_bci_host_pull_e2e.py` (líneas 1-12,
66-75: doble `FakeS3`); `scripts/dev_sandbox.py`;
`e4bc9184:docs/accreditation-window-plan.md` (§7, §11 y «Decisiones del propietario
pendientes»); `docs/independence-single-owner-analysis.md`;
`docs/c8-single-owner-contract-proposal.md`; `docs/c8-amendment-single-owner.md`;
`docs/c8-accreditation-plan.md`. La observación de WSL (§5.2) fue de solo lectura
el 2026-12-18 (listado de distribuciones y lectura de `/etc/wsl.conf`, PID 1,
versiones); no cambió nada. Los IDs (`OD-*`, `IM-*`, `MO-*`, `CM-*`, `RC-*`,
`RS-*`, `CF-*`, `NR-*`, `M-*`) son nombres de trabajo. Las cifras de vigencia,
enfriamiento, ausencia ⟨X horas⟩ y presupuestos de tiempo son **propuestas**.

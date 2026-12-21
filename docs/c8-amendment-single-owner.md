# Evaluación de enmienda de C8: operación con propietario único

**Estado al 2026-12-18: PROPUESTA sin ratificar. C8 sigue en NO-GO.**
Este documento evalúa y redacta una enmienda; no la aplica, no modifica ningún
contrato vigente, no designa a nadie, no abre canales, no ejecuta nada (sin
AWS/SSM/Docker/red, sin BAB/BBR) y no acredita nada. Línea base de las citas:
commit `96023fa3`.

Complementa `docs/c8-accreditation-plan.md` (qué falta) y
`docs/broker-unit-and-a12-window.md` (ventana A-12). El requisito normativo
vive en `docs/host-pull-closeout-and-recovery.md` §5.

## 0. Resumen de la evaluación

| Pregunta | Respuesta |
|---|---|
| ¿Cumple esta enmienda el requisito original de suplente? | **No.** El suplente **sigue sin existir**. La enmienda no lo declara cumplido y no simula una persona: sustituye el requisito por un **gate alternativo** con criterios verificables y una aceptación expresa del riesgo (§4, §6). |
| ¿Permite el contrato vigente adoptarla sin cambiar texto/SHA? | **No** (§1). Exige cambiar el texto de `host-pull-closeout-and-recovery.md` §5 y de la fila C8 de la matriz; ambos cambian de SHA. |
| ¿Destraba por sí sola la ventana A-12? | **No.** Otros gates exigen **dos personas distintas** y no se enmiendan aquí (§2). Con un único humano siguen sin poder cumplirse. |
| ¿Qué alcance es defendible? | Solo **sandbox**, con vigencia acotada y SSM repuesto al cierre de cada ventana. **No** cubre el enmascarado permanente de SSM en PROD (§7). |
| Recomendación | Ratificar la enmienda únicamente para el ensayo de C8 y el enmascarado en sandbox, **después** de que el propietario decida cómo resolver los gates de dos personas (§2). Hasta entonces: NO-GO. |

## 1. Contrato vigente: ¿admite la enmienda?

**No la admite sin cambiar su texto (y por tanto su SHA).** El requisito de
suplente está redactado como condición de GO, no como recomendación:

| Dónde (en `96023fa3`) | Texto vigente | Efecto |
|---|---|---|
| `docs/host-pull-closeout-and-recovery.md` §5, fila **Titular** (línea 298) | «Persona con nombre **y un suplente**, designados por escrito por el propietario; no el firmante del acto A-12 final ni el implementador del cambio. **Sin titular y suplente vigentes no hay GO.**» | Exige suplente; prohíbe titular = firmante final/implementador |
| Ídem, fila **Gate** (línea 304) | «… un titular **sin suplente** o un ensayo sin acta es **STOP del bloque 11 (enmascarado)**» | Convierte la ausencia en STOP |
| `docs/host-agent-pull-dependency-matrix.md`, fila C8 (línea 37) y punto «Propietario» (línea 54) | «titular/suplente/SSH/RTO», «8 decisiones del propietario sin respuesta» | Declara C8 pendiente y NO-GO |
| `docs/broker-unit-and-a12-window.md` §2.2, §2.8, `T_PRE`, AE-6a/AE-C8 | Repiten el STOP (derivados del §5) | Deben alinearse tras ratificar |
| `docs/c8-accreditation-plan.md` §3 F-1, §4, §5 C8-1, §7 | Admiten una «excepción» **solo** como enmienda explícita ratificada por el propietario | Es la vía prevista; no es un permiso por sí mismo |

Comprobaciones hechas en `96023fa3`:

- Ningún test, workflow ni fichero JSON de `scripts/`, `infra/` o
  `.github/workflows/` referencia `host-pull-closeout-and-recovery.md` ni la
  matriz por contenido (solo comentarios en `release_pull_closeout.py` líneas 9
  y 75). Cambiar §5 **no** rompe un contrato automático conocido.
- `docs/host-agent-signer-accreditation.md` **sí** está leído por tests
  (`test_bci_host_agent_bucket_guards.py`, `test_bci_host_agent_pollsignal.py`).
  La enmienda **no debe tocarlo**.
- La RTO de §5 (línea 299) es «propuesta no vinculante hasta ratificarla»; el
  suplente (línea 298) no lleva esa salvedad: es normativo.

Consecuencia: la enmienda requiere (a) ratificación escrita del propietario con
ID/versión, (b) un commit que edite las filas citadas, (c) `bci fast` y Full CI
del SHA resultante y (d) revisión por quien no haya redactado el cambio, si el
propietario dispone de ella (§6, R-8). Hasta entonces el texto vigente manda.

## 2. Lo que la enmienda NO puede resolver: gates de dos personas

El propietario único no puede cumplir estos requisitos. **No se enmiendan aquí**;
cada uno necesita su propia decisión. Mientras no se resuelvan, los bloques que
dependen de ellos quedan bloqueados aunque C8 se acredite.

| Requisito | Dónde | Bloque afectado |
|---|---|---|
| Titular y suplente **no** son el firmante del A-12 final ni el implementador | closeout §5, fila Titular (línea 298) | `T_PRE`, acta A-12 final |
| Liberación de rollback pull con **dos aprobaciones Ed25519 de personas distintas** | closeout §4.2 (línea 220); §4.3 pasos 3 y 4 (líneas 257, 275: «dos personas presentes», «dos personas, dos claves») | AE-4 por la vía pull |
| Observador de evidencia **distinto** del propietario y del verificador del install | closeout §7, hallazgo 6 (línea 338) | AE-5 (closeout pull) |
| Bundle A-0…A-12 revisado y tabla A-12 firmada por **persona distinta** de quien instaló/ejecutó | runbook (línea 843); signer §2.6 (líneas 919-920) | Acta A-12, declaración del canal pull |
| «Dos personas presentes» en la apertura de la ventana | `broker-unit-and-a12-window.md` §2.4 paso 0 y `T_PRE` | AE-6a, AE-2…AE-5 |

Qué implica, sin simular nada:

- Si Ardi es además el propietario y el único humano, **no hay segunda persona**
  para firmar rollback, observar el cierre ni revisar el acta A-12. Ninguna
  enmienda de C8 lo arregla; hace falta designar una segunda persona real o
  enmendar cada gate con su propio gate alternativo.
- El **ensayo de C8** sí puede hacerse con una sola persona porque usa
  recuperación directa en el host (SSH/consola), no la liberación de rollback
  pull (§7, S-7). Eso acredita el canal de rescate; **no** acredita el flujo
  pull de rollback.
- Si Ardi es titular **y** implementador, la cláusula de separación (§5, línea
  298) se incumple. Esta enmienda **no** la levanta: el propietario debe decir
  quién implementa y quién firma el A-12 final (otra persona) o promover una
  enmienda separada.

## 3. Texto propuesto de la enmienda (C8-AMD-1)

Reemplazaría las filas **Titular** y **Gate** de §5 por las siguientes (el resto
de §5 —RTO, Canal, Ensayo, Evidencia, Contingencia— se conserva y se refuerza
con los criterios de §4):

> **Titular (modo propietario único).** El propietario designa por escrito un
> titular con nombre (**Ardi**). **No se designa suplente humano**: el requisito
> de suplente **no se da por cumplido**; queda diferido y vigente como
> objetivo. Mientras no se designe suplente, el bloque de enmascarado puede
> proceder **solo** si se cumple el Gate alternativo GA-1…GA-11 y consta la
> aceptación expresa del riesgo residual R-1…R-9 firmada por el propietario. La
> separación «titular distinto del firmante del acto A-12 final y del
> implementador» **no** se modifica por esta enmienda.
>
> **Gate (modo propietario único).** STOP del enmascarado si: RTO incumplido; un
> canal depende de SSM, Roles Anywhere o el Host Agent; cualquiera de GA-1…GA-11
> está en FAIL o INCIERTO; el ensayo carece de acta; falta la aceptación de
> riesgo vigente; la enmienda ha caducado o fue revocada; o el propietario no
> está declarado disponible durante la ventana (GA-9). La designación posterior de
> un suplente **no** retrofecha: se acredita de nuevo conforme a §5 original.
>
> **Ámbito y vigencia.** Solo sandbox. Vigencia propuesta: ⟨N⟩ días desde la
> ratificación (propuesta: 90), revocable en cualquier momento. No cubre PROD.

Metadatos a fijar al ratificar: ID `C8-AMD-1`, versión, fecha UTC, propietario,
SHA base (`96023fa3` o el vigente) y SHA resultante tras el commit de enmienda.

## 4. Gate alternativo (criterios verificables)

Todos obligatorios. Cualquier FAIL o INCIERTO = no acreditado; no se baja el
umbral. «Evidencia» se archiva en el expediente privado (fuera de Git) y solo se
publica saneada.

| ID | Criterio | PASS | FAIL | Evidencia |
|---|---|---|---|---|
| GA-1 | Titular designado por escrito | Registro con nombre (Ardi), fecha UTC, vigencia; propietario identificado; indicado si titular = propietario | Sin registro o sin vigencia | Registro de designación |
| GA-2 | Aceptación expresa del riesgo residual | Anexo A firmado por el propietario, versión y caducidad, **vigente** en la ventana | Sin firma, caducada o genérica | Anexo A firmado |
| GA-3 | Canal SSH: regla de firewall | Lectura de la regla de Lightsail: TCP/22 con **origen = solo la IP del propietario (/32)**; sin `0.0.0.0/0` ni `::/0` en 22; sin otras reglas ampliadas | Origen más amplio, regla ausente o lectura no fresca | Readback fechado de la regla (IP saneada) |
| GA-4 | Canal SSH: clave | Clave `LightsailDefaultKey` en poder del propietario; **huella** coincide con la autorizada en el host; ubicación de custodia registrada | Clave no localizable, huella distinta o clave compartida | Huella y descripción de custodia (sin la clave) |
| GA-5 | **Conexión SSH verificada** | Login real como usuario no-SSM al host, comando de solo lectura con eco de `id`, `hostname`, estado de la unit SSM y `readlink -e /srv/bakata/current`; tiempo medido | Fallo de conexión, uso de SSM, o salida no capturada | Transcripción saneada y `t_ssh` |
| GA-6 | **Consola web de Lightsail disponible** | Sesión de navegador al mismo host con prompt de shell; identidad de consola que **no** depende de `BakataProdSSMRole`; **comprobado con la regla GA-3 vigente** | No conecta con la regla restringida (entonces no es un segundo canal independiente de la regla) o depende de SSM | Captura saneada de la sesión y `t_console` |
| GA-7 | **Restauración de acceso** | Con SSH bloqueado a propósito en el sandbox, el acceso se restablece por la consola/gestión de Lightsail y se verifica con un nuevo GA-5 | No se restablece, o se restablece usando SSM | Transcripción, `t_lockout`, `t_restored` |
| GA-8 | **Tiempo medido ≤ RTO** | `t_recovered - t_alert ≤ 60 min` con marcas UTC persistidas; si se ratifica, acceso (`t_access - t_alert`) ≤ 30 min | RTO excedido o marcas ausentes | Fichero de marcas (§8) |
| GA-9 | Disponibilidad del propietario en la ventana | Declarada por escrito antes de `T_MASK`: localizable, con equipo y clave, IP de origen vigente y sin viaje/ausencia previstos hasta `T_RESTORE` + 24 h | Declaración ausente o desmentida durante la ventana | Declaración fechada |
| GA-10 | Recuperación en sandbox con SSM enmascarado | Por SSH/consola: `recover()`, install y rollback **directo** de dos releases exactas y `unmask`, con SSM `inactive`/`masked` durante todo el ensayo y sin credenciales SSM/SSO | Cualquier dependencia de SSM/IMDS/SSO, ambigüedad de journal/puntero, estado comercial no verificado | Journal saneado, `readlink -e`, estado SSM, tiempos |
| GA-11 | Acta y expediente | Acta con la plantilla del Anexo B, firmada por titular y propietario, con la declaración de que el suplente **no** se cumple | Acta sin firma, sin tiempos o sin la declaración | Acta + índice de evidencias |

Se conservan de §5 original: RTO 60 min (a ratificar por escrito antes del
ensayo), ensayo en sandbox con SSM enmascarado, evidencia de recuperación y acta
de acreditación. También **se conserva** el ensayo 2 de §5 (PROD, solo lectura,
sin cambios) como prueba de que la regla y la clave reales de PROD funcionan; sin
él, GA-3…GA-6 solo se habrían probado en el sandbox.

Desviaciones declaradas respecto de §5 (deben aparecer en el acta):

1. **Sin suplente** (objeto de la enmienda).
2. La clave `LightsailDefaultKey` es **persistente** (clave por defecto de la
   cuenta/región), no una credencial de ensayo: «revocación/rotación de la
   credencial de ensayo» se sustituye por «registro de que no salió del equipo
   del propietario y, si hubo exposición, rotación antes de reutilizar». No
   afirmar que se pueda revocar sin más: verificar el procedimiento de
   rotación en el acto.
3. Si titular = propietario, la firma de acta «titular y propietario» la emite
   una sola persona en dos capacidades: se declara y el riesgo se acepta en R-8.

## 5. Evaluación de las vías de recuperación

| Vía | Qué aporta | Qué no garantiza | Punto a verificar |
|---|---|---|---|
| **A. SSH directo** (TCP/22 restringido a la IP del propietario, `LightsailDefaultKey`) | Acceso al host sin SSM, Roles Anywhere ni Host Agent; control total para `recover()`/rollback | Acceso si cambia la IP del propietario, se pierde la clave o el equipo, o el propietario no está | Origen /32 exacto (GA-3), huella (GA-4) y login real (GA-5) |
| **B. Consola web de Lightsail** | Segundo camino de gestión: shell en navegador y edición del firewall sin depender de la IP del equipo | Acceso si se pierde la identidad de consola (cuenta/MFA/SSO) o si la regla de 22 también bloquea el cliente de navegador | **Comprobar** si, con 22 restringido a una sola IP, la sesión de navegador conecta; no suponerlo (GA-6). Si no conecta, la vía B sirve para **reparar el firewall** (GA-7), pero no es un shell independiente |
| Modo común | Ambas son independientes de SSM | **Ambas dependen del mismo humano**, de su identidad de AWS y, en parte, de su IP/equipo: fallo de modo común | Se acepta explícitamente en el Anexo A |

Un único humano con un único dispositivo y una única identidad de consola no
produce redundancia real; produce dos rutas con un punto de fallo común. Por eso
GA-2 y GA-9 son obligatorios y por eso la enmienda no sirve para PROD sin un
análisis aparte (§7).

## 6. Riesgo residual de indisponibilidad del propietario

Estos riesgos **no se eliminan**; se aceptan. Las mitigaciones reducen la
probabilidad o el impacto pero no reemplazan a un suplente.

| ID | Escenario | Efecto con SSM enmascarado | Mitigación verificable (no eliminatoria) |
|---|---|---|---|
| R-1 | Enfermedad o incapacidad del propietario durante la ventana o con SSM aún enmascarado | Nadie puede recuperar o reponer SSM; el host queda sin ruta de rescate | GA-9: ventana solo con disponibilidad declarada; `T_RESTORE` obligatorio al cierre; límite máximo de duración enmascarado fijado en el acto |
| R-2 | Viaje: sin conectividad, otro horario o IP de origen distinta | SSH bloqueado por la regla /32; consola quizá sin equipo | Ninguna ventana con viaje previsto; IP de origen verificada el mismo día (GA-3) |
| R-3 | Pérdida, robo o fallo del equipo | Sin clave ni sesión de consola | Copia de la clave en custodia offline separada y probada (no la usa otro humano); inventario de custodia en GA-4 |
| R-4 | Pérdida de la clave `LightsailDefaultKey` o compromiso de la clave | Pérdida de la vía A, o acceso ajeno al host | Custodia offline; procedimiento de rotación probado antes de acreditar; reducción de la regla 22 si hay sospecha |
| R-5 | Cambio de IP del propietario (ISP dinámica) | SSH inaccesible sin editar la regla | Se repara por vía B (GA-7); comprobar IP en cada ventana |
| R-6 | Pérdida de acceso a la identidad de consola (MFA, SSO, cuenta) | Pierde la vía B y la reparación del firewall | Recuperación de cuenta documentada y probada; no usar `BakataProdSSMRole` |
| R-7 | Indisponibilidad coincidente con un incidente comercial en el host | Sin rescate durante el RTO | Ventanas fuera de horas críticas; sandbox únicamente |
| R-8 | Ausencia de segunda persona: no hay revisión independiente de la propia acreditación | Un error del titular no lo detecta nadie; titular = propietario firma sus propias pruebas | Evidencia máquina-verificable con hashes y marcas; commit en Git de las partes públicas; revisión independiente futura cuando exista, y se registra su ausencia |
| R-9 | Fallo de modo común (R-1…R-6 a la vez) o caducidad no vigilada de la enmienda | Pérdida simultánea de ambas vías | Caducidad corta; revocación inmediata si cambia el titular, la clave, la IP de la regla o el host |

**Condiciones operativas mientras se opere sin suplente** (parte del texto
aceptado):

1. SSM solo se enmascara dentro de una ventana autorizada y se repone en
   `T_RESTORE`; no queda enmascarado fuera de ella.
2. No se abre ventana sin la declaración GA-9 firmada antes de `T_MASK`.
3. Si el propietario no confirma disponibilidad en el cierre de la ventana, **no
   se inicia** el siguiente bloque.
4. Cualquier cambio de titular, clave, regla de firewall, IP o host invalida el
   acta y exige repetir el ensayo.

### Anexo A. Aceptación expresa del riesgo residual (plantilla)

```text
ACEPTACIÓN DE RIESGO RESIDUAL - C8-AMD-1 (versión ⟨v⟩)
Fecha/hora UTC: ⟨…⟩            Propietario: ⟨nombre⟩
Titular designado: Ardi        ¿Titular = propietario?: ⟨sí / no⟩
SHA base: ⟨…⟩                  SHA de la enmienda ratificada: ⟨…⟩

1. Declaro que NO existe suplente humano designado y que el requisito de
   suplente de docs/host-pull-closeout-and-recovery.md §5 NO se da por
   cumplido por esta aceptación.
2. Conozco y acepto los riesgos R-1…R-9 de docs/c8-amendment-single-owner.md §6:
   la recuperación depende de una sola persona, un solo dispositivo/clave y una
   sola identidad de consola. En caso de enfermedad, viaje, pérdida del equipo o
   de la clave, o pérdida de acceso a la cuenta, el host con SSM enmascarado puede
   quedar sin ruta de recuperación dentro del RTO.
3. El ámbito es SOLO sandbox. No cubre enmascarado de SSM en PROD.
4. Vigencia: ⟨N⟩ días desde esta fecha; caduca automáticamente; revocable.
5. Condiciones operativas de §6 aceptadas: ⟨sí⟩.
6. Reconozco que los gates de dos personas (rollback pull, observador, revisión
   del acta A-12) NO quedan cubiertos por esta aceptación.

Firma del propietario: ⟨firma / identificador de firma⟩
```

## 7. Qué NO cubre la enmienda

1. **No cumple ni sustituye el suplente.** Lo difiere; el objetivo sigue vigente.
2. **PROD:** ni el enmascarado permanente ni el A-12 final. Con un único humano y
   SSM enmascarado de forma indefinida, la indisponibilidad del propietario
   significa pérdida de rescate indefinida; exige un análisis y una aceptación
   propios (p. ej. condiciones de reposición de SSM por defecto).
3. Los **gates de dos personas** de §2 (rollback pull, observador, revisión y
   firma del acta A-12, cláusula de separación).
4. La acreditación del **canal pull** (A-0…A-12, Full CI, revisión, piloto de 7
   días), la unidad del broker y cualquier efecto en PROD.
5. Cualquier **restauración de datos**, cambio comercial o uso de `SendCommand`.
6. Que el ensayo de C8 acredite el flujo de **rollback pull**: solo acredita la
   recuperación directa por SSH/consola.
7. Que la acreditación **sobreviva** a cambios de titular, clave, IP de la regla,
   host o caducidad.

## 8. Evidencia requerida

Al expediente privado, fuera de Git. Estructura **ilustrativa** (no es un
esquema versionado del repositorio; valores simulados):

```json
{
  "amendment": {"id": "C8-AMD-1", "version": "⟨v⟩", "ratified_utc": "⟨…⟩",
                "expires_utc": "⟨…⟩", "scope": "sandbox"},
  "titular": "Ardi", "suplente": "NO DESIGNADO",
  "titular_is_owner": "⟨true|false⟩", "rto_minutes": 60, "access_budget_minutes": "⟨30 | null⟩",
  "channel_ssh": {"user": "⟨usuario no-SSM⟩", "key_name": "LightsailDefaultKey",
                  "key_fingerprint": "⟨huella⟩", "port22_source": "⟨IP/32 saneada⟩",
                  "wide_rule_present": false, "verified": true, "t_ssh_s": 0},
  "channel_console": {"identity_not_ssm_role": true, "connects_with_restricted_22": "⟨true|false⟩",
                      "verified": true, "t_console_s": 0},
  "access_restoration": {"t_lockout": "…", "t_restored": "…", "via": "console", "verified": true},
  "marks": {"T_MASK": "…", "t_alert": "…", "t_access": "…", "t_recovered": "…", "T_RESTORE": "…"},
  "derived": {"access_minutes": 0, "recovery_minutes": 0, "ssm_masked_throughout": true},
  "rehearsal": {"releases": ["⟨A⟩", "⟨B⟩"], "install_ok": true, "rollback_ok": true,
                "commercial_state_verified": true, "verdict": "PASS|FAIL"},
  "prod_readonly": {"ssh_ok": true, "console_ok": true, "current_release": "⟨readlink⟩",
                    "changes_made": false},
  "risk_acceptance": {"annex_a_signed": true, "owner_available_declared": true},
  "key_custody": {"location": "⟨descripción⟩", "exposed": false, "rotation_procedure_tested": "⟨…⟩"}
}
```

Reglas de lectura: `recovery_minutes ≤ 60`; `access_minutes ≤ access_budget`
si se ratificó; `wide_rule_present=false`; `ssm_masked_throughout=true` durante
el ensayo; `changes_made=false` en PROD; `suplente = "NO DESIGNADO"` (cualquier
otro valor requeriría una persona real y haría innecesaria la enmienda).

Otros ficheros del expediente: readback de la regla de firewall (antes y
después), transcripciones saneadas de SSH y consola, journal de install/rollback,
hashes de las evidencias, marcas UTC persistidas y el acta firmada.

## 9. Procedimiento de ensayo en sandbox (a ejecutar solo con autorización)

Con autorización escrita `ACT-C8-REHEARSAL-SBX` + enmienda ratificada + GA-9.
Una sola sesión; cada marca se persiste al asignarla. Los comandos son
**plantillas**: usuario, host, rutas e IP se fijan en el acto.

| Paso | Marca | Acción | PASS | STOP |
|---|---|---|---|---|
| S-0 | `T_PRE` | Verificar enmienda vigente, Anexo A firmado, GA-9, RTO ratificado, regla y huella (GA-3/GA-4) | Todo vigente | Cualquier ítem faltante |
| S-1 | `T_OPEN` | Baseline: SSM `active`/`enabled`; `readlink -e /srv/bakata/current`; hashes de la versión actual; reloj | Datos guardados | Reloj >5 s |
| S-2 | `t_ssh0` | Login SSH de prueba (GA-5): `ssh -i "$KEY" -o IdentitiesOnly=yes -o BatchMode=yes "$USER@$HOST" 'id; hostname; systemctl is-enabled amazon-ssm-agent; readlink -e /srv/bakata/current'` | Salida capturada, `t_ssh` medido | No conecta, o usa SSM |
| S-3 | `t_con0` | Abrir la consola web con la regla restringida (GA-6) | Prompt de shell o resultado «no conecta» registrado | Dependencia de `BakataProdSSMRole` |
| S-4 | `T_MASK` | Parar y enmascarar SSM en el sandbox; retirar credenciales; `! -r` | `inactive` + `masked` | Reactivación de SSM |
| S-5 | `t_alert` / `T_RTO0` | Inicio del reloj del RTO (60 min); acceso por SSH (o por consola) | `t_access` ≤ presupuesto de acceso | RTO agotado |
| S-6 | `t_recover0` | `recover()` del adaptador de rescate; verificar journal/puntero | Terminal `rolled-back` o estado limpio | Journal ambiguo |
| S-7 | `t_install` | Instalar la release B desde A, verificar; después rollback directo a A (no la liberación pull) | Puntero/montajes/salud/runtime = A; backup/restore verificado | Estado comercial no verificable, ambigüedad |
| S-8 | `t_lockout` | Con permiso explícito, bloquear a propósito el acceso SSH del sandbox (regla de origen); confirmar que SSH falla | SSH falla como se esperaba | No hay vía de reparación |
| S-9 | `t_restored` | Restaurar el acceso desde la gestión/consola de Lightsail y repetir GA-5 | SSH vuelve; regla original restaurada | Reparación solo posible con SSM |
| S-10 | `T_RESTORE` / `t_recovered` | `systemctl unmask`/`start` de SSM; reponer credenciales | SSM `active` | No repone en tiempo |
| S-11 | `T_CLOSE` | Calcular `recovery_minutes` y `access_minutes`; guardar readback final de la regla | `recovery_minutes ≤ 60` | RTO excedido |
| S-12 | — | Verificar que la clave no salió de la custodia; registrar rotación si hubo exposición | Custodia confirmada | Exposición sin rotación |
| S-13 | — | Redactar acta (Anexo B) y firmar | Acta firmada con la declaración de suplente no cumplido | Falta de firma |

Reglas: SSM permanece enmascarado de S-4 a S-10 y ningún paso lo usa; el estado
local del sandbox no se borra; un FAIL no se convierte en PASS repitiendo sin
diagnóstico. Si GA-6 resulta «no conecta», el acta registra FAIL de la vía B
como shell independiente; el propietario decide si la reparación de firewall
por consola (S-9) basta como segunda ruta, con riesgo R-6 aceptado.

## 10. Plantilla de acta de acreditación (Anexo B)

```text
ACTA DE ACREDITACIÓN C8 - MODO PROPIETARIO ÚNICO (enmienda C8-AMD-1)
Versión del acta: ⟨v⟩     Fecha/hora UTC: ⟨…⟩
Entorno ensayado: sandbox ⟨id⟩     Host: ⟨id⟩     SHA del repositorio: ⟨…⟩
Enmienda: ID C8-AMD-1 versión ⟨v⟩, ratificada ⟨fecha⟩, vigente hasta ⟨fecha⟩
Anexo A (aceptación de riesgo) firmado: ⟨sí/no⟩, referencia ⟨…⟩

1. PERSONAS
   Titular: Ardi
   Propietario: ⟨nombre⟩     ¿Titular = propietario?: ⟨sí/no⟩
   Suplente: NO DESIGNADO. El requisito de suplente de
   host-pull-closeout-and-recovery.md §5 NO se declara cumplido por esta acta.
   Implementador del cambio: ⟨nombre⟩    Firmante del A-12 final: ⟨nombre⟩
   (la separación de §5 NO está enmendada)

2. CANAL INDEPENDIENTE
   Vía A: SSH TCP/22, origen ⟨IP/32 saneada⟩, clave LightsailDefaultKey,
          huella ⟨…⟩ - conexión verificada: ⟨PASS/FAIL⟩ t=⟨s⟩
   Vía B: consola web de Lightsail - disponible con la regla restringida:
          ⟨sí/no⟩ - identidad no dependiente de BakataProdSSMRole: ⟨sí/no⟩
   Restauración de acceso (bloqueo → reparación): ⟨PASS/FAIL⟩
          t_lockout ⟨…⟩ t_restored ⟨…⟩
   Independencia de SSM/Roles Anywhere/Host Agent: ⟨confirmada/no⟩

3. TIEMPOS (RTO 60 min)
   T_MASK ⟨…⟩  t_alert ⟨…⟩  t_access ⟨…⟩  t_recovered ⟨…⟩  T_RESTORE ⟨…⟩
   access_minutes ⟨…⟩ (presupuesto ⟨…⟩)   recovery_minutes ⟨…⟩ (≤ 60)

4. ENSAYO SANDBOX (SSM enmascarado durante todo el ensayo: ⟨sí/no⟩)
   recover(): ⟨PASS/FAIL⟩   install B: ⟨…⟩   rollback a A: ⟨…⟩
   Estado comercial verificado: ⟨…⟩   unmask: ⟨…⟩

5. ENSAYO PROD SOLO LECTURA (conservado de §5): ⟨PASS/FAIL/NO REALIZADO⟩
   ssh ⟨…⟩ consola ⟨…⟩ current ⟨…⟩ cambios realizados: ⟨no⟩

6. CRITERIOS GA
   GA-1 ⟨⟩ GA-2 ⟨⟩ GA-3 ⟨⟩ GA-4 ⟨⟩ GA-5 ⟨⟩ GA-6 ⟨⟩
   GA-7 ⟨⟩ GA-8 ⟨⟩ GA-9 ⟨⟩ GA-10 ⟨⟩ GA-11 ⟨⟩
   Resultado global: ⟨PASS solo si todos PASS; cualquier FAIL/INCIERTO = NO ACREDITADO⟩

7. DESVIACIONES DECLARADAS
   a) Sin suplente (enmienda).
   b) Clave persistente (no credencial de ensayo): custodia ⟨…⟩, exposición ⟨no/sí⟩.
   c) Titular = propietario: firma en dos capacidades ⟨sí/no⟩.
   d) ⟨otras⟩

8. RIESGOS ACEPTADOS: R-1…R-9 (Anexo A). Caducidad: ⟨fecha⟩.

9. LÍMITES: no cubre PROD, no cubre gates de dos personas, no acredita el canal
   pull ni el rollback pull.

10. CIERRE DE CLAVE/REGLA: regla de firewall restaurada y verificada ⟨sí/no⟩.

Firma del titular: ⟨…⟩        Firma del propietario: ⟨…⟩
Revisión independiente (si existe): ⟨nombre / «NO DISPONIBLE»⟩
```

## 11. Cambios que implicaría ratificar la enmienda

Ningún fichero se modifica aquí. Si el propietario ratifica, un commit **aparte**
(docs-only, con `python scripts/bci.py fast` y Full CI del SHA exacto) tocaría:

| Fichero | Cambio |
|---|---|
| `docs/host-pull-closeout-and-recovery.md` §5 | Filas Titular y Gate según §3; referencia a esta enmienda |
| `docs/host-agent-pull-dependency-matrix.md` | Fila C8 (línea 37) y punto «Propietario» (línea 54): estado y nota de enmienda |
| `docs/broker-unit-and-a12-window.md` | §2.2, §2.8, `T_PRE`, AE-6a/AE-C8 y JSON de marcas: aceptar `suplente = "NO DESIGNADO"` solo con enmienda vigente |
| `docs/c8-accreditation-plan.md` | F-1, §4, C8-1, §7, §8 |
| `docs/host-agent-signer-accreditation.md` | **No tocar** (leído por tests) |

La ratificación debe registrar ID, versión, SHA base y SHA resultante. Un GO de
sandbox no se traslada a PROD.

## 12. Veredicto de la evaluación

- **Admisibilidad:** la enmienda es formulable y verificable como **gate
  alternativo** del suplente, pero requiere cambio de texto/SHA del contrato (§1).
- **Suficiencia:** insuficiente por sí sola para destrabar A-12 mientras existan
  los gates de dos personas (§2).
- **Riesgo:** el modo de fallo común (un humano, un dispositivo, una identidad de
  consola) no se corrige con evidencia; solo se acepta (§6).
- **Estado resultante:** C8 permanece en **NO-GO**. Pasaría a «ensayable en
  sandbox» únicamente con: enmienda ratificada, Anexo A firmado, RTO ratificado,
  las 8 decisiones del propietario respondidas, la decisión sobre los gates de
  dos personas y las autorizaciones `ACT-C8-*` de `docs/c8-accreditation-plan.md`
  §8.

## 13. Fuentes y límites

Fuentes en `96023fa3`: `docs/host-pull-closeout-and-recovery.md` §4.2, §4.3, §5,
§7; `docs/host-agent-pull-dependency-matrix.md` (C8); `docs/host-agent-operations-runbook.md`
(línea 843); `docs/host-agent-signer-accreditation.md` §2.6;
`docs/c8-accreditation-plan.md`; `docs/broker-unit-and-a12-window.md`. No se
ejecutó nada ni se verificó en vivo la regla de firewall, la clave, la consola ni
el comportamiento de Lightsail con el puerto 22 restringido: todo lo marcado
«comprobar» es insumo del ensayo. Las cifras (titular Ardi, RTO 60 min, 22
restringido a la IP del propietario, `LightsailDefaultKey`) proceden del
operador. Los IDs (`C8-AMD-1`, `GA-*`, `R-*`, `ACT-*`) son nombres de trabajo.

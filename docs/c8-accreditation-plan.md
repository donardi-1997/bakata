# Plan de acreditación de C8 (recuperación independiente de SSM)

**Estado al 2026-12-18: NO-GO para enmascarar SSM y para acreditar C8.**
Este documento es un plan: no ejecuta nada, no designa personas, no abre
canales y no acredita. Complementa `docs/host-pull-closeout-and-recovery.md` §5
(requisitos), `docs/host-agent-pull-dependency-matrix.md` (fila C8) y
`docs/broker-unit-and-a12-window.md` (ventana A-12). Donde haya diferencia, el
requisito de §5 del documento de cierre manda; aquí solo se ordena el trabajo
que falta.

## 1. Qué es C8 y qué no es

C8 acredita que, **con SSM parado y enmascarado**, personas designadas pueden
recuperar el host (acceso, `recover()`/rollback, vuelta a SSM) dentro del RTO,
por un canal **independiente** de SSM, Roles Anywhere y Host Agent.

- No lo cierra la unidad del broker, ni A-12 PASS, ni un test verde, ni un
  inventario de solo lectura.
- No acredita el canal pull (faltan A-0…A-12, Full CI, revisión y piloto de 7
  días) ni autoriza efectos en PROD.
- Es **prerrequisito** de enmascarar SSM (sandbox en A-12 y PROD), no al revés.

## 2. Situación actual (no hay canal acreditado)

| Elemento | Estado 2026-12-18 | Fuente |
|---|---|---|
| Titular | **Ardi** (designación del operador para esta preparación; falta ratificación escrita del propietario) | Operador; closeout §5 |
| Suplente | **PENDIENTE** | Operador; closeout §5 (sin suplente = sin GO) |
| RTO | 60 min propuesto por el operador; **no ratificado** (la propuesta §5 es acceso ≤30 min + vuelta ≤60 min) | closeout §5 |
| Canal independiente | **No probado**: el nodo solo es alcanzable por SSM; no hay custodia SSH/consola/claves verificada | Inventario 2026-12-18, closeout §5 |
| Ensayo sandbox con SSM enmascarado | No realizado | Matriz C8 |
| Ensayo PROD de solo lectura por canal independiente | No realizado | closeout §5 |
| Acta firmada por titular y propietario | No existe | closeout §5 |
| 8 decisiones operativas del propietario | Sin respuesta (la matriz las cuenta; su detalle no está en este documento: tomarlo del expediente del propietario) | Matriz C8 y «Propietario» |

## 3. Qué falta, en orden

| # | Falta | Quién | Evidencia que lo cierra | Bloquea |
|---|---|---|---|---|
| F-1 | **Suplente nombrado por escrito** (o excepción ratificada, §5) | Propietario | Registro de designación con fecha UTC, persona y vigencia | Todo enmascarado (STOP) |
| F-2 | Ratificar titular (Ardi) y comprobar separación: ni el firmante del acto A-12 final ni el implementador del cambio, ni titular=suplente | Propietario | Registro de roles por acto | F-1, acta |
| F-3 | **Ratificar RTO** por escrito (60 min de vuelta a SSM/rollback; fijar también el plazo de acceso) | Propietario | Decisión con ID y versión | Ensayo |
| F-4 | **Elegir y aprovisionar el canal independiente**: SSH con clave en custodia offline o SSH por navegador de la consola Lightsail con identidad IAM que no dependa de `BakataProdSSMRole`; registrar identidad, obtención y revocación de credencial, y regla IP/puerto del firewall sin abrir más de lo aprobado | Propietario + implementador | Descripción del canal, huella de clave, regla de firewall, política de revocación | Ensayo |
| F-5 | Contestar las 8 decisiones operativas de la ventana viva (matriz) | Propietario | Registro de decisiones | Ventana |
| F-6 | **Ensayo 1 (sandbox, SSM enmascarado):** por el canal independiente, `recover()`, install y rollback de **dos releases exactas** y `unmask`, midiendo tiempos | Titular (y suplente en la repetición) | Evidencia JSON del ensayo (§6), journal saneado, tiempos | Acta |
| F-7 | **Ensayo 2 (PROD, solo lectura y sin cambios):** autenticar por el canal independiente, `systemctl is-active/is-enabled` de la unit SSM, `readlink -e /srv/bakata/current`, leer journal, registrar tiempo hasta acceso | Titular | Capturas saneadas y tiempo | Acta |
| F-8 | **Acta** firmada por titular y propietario con fecha/UTC, identidad usada, huella de la clave, tiempos frente al RTO, comandos y salidas saneadas, PASS/FAIL y revocación/rotación de la credencial de ensayo | Titular + propietario | Acta | Cierre de C8 |
| F-9 | Revocar o rotar la credencial del ensayo y confirmar el firewall | Implementador | Evidencia de revocación | Acta |
| F-10 | Registrar el cierre en la matriz (fila C8) con la versión del acta | Propietario | Commit de la matriz | Declaración |

### 3.1 Nota sobre ensayos y suplente

§5 del documento de cierre convierte «titular sin suplente» en STOP **del
bloque de enmascarado**. El ensayo 1 enmascara SSM en el sandbox, así que
**también queda bloqueado** mientras F-1 esté abierto (no se puede ensayar el
enmascarado sin cumplir su propio gate). El ensayo 2 (lectura PROD) no enmascara,
pero necesita su propia autorización y el canal de F-4; sin ensayo 1 el acta no
puede cerrarse.

## 4. Suplente nombrado o excepción ratificada

Camino preferente: **nombrar suplente** (F-1). Cumple §5 sin cambiar el gate.

Una **excepción** solo puede existir como enmienda explícita del gate de §5,
ratificada por el propietario por escrito antes de cualquier GO. Hoy no existe
ninguna. Si el propietario decidiera crearla, propuesta de mínimos (no
vinculante hasta ratificarse):

- Registro con ID/versión, motivo, quién la acepta y fecha de caducidad corta.
- Alcance **solo sandbox** y solo el ensayo 1 de C8; **no** cubre enmascarar SSM
  en PROD.
- Compensación nominal: el propietario (o persona identificada) localizable y
  con acceso al canal durante toda la ventana, RTO medido igual, y dos personas
  presentes (titular + verificador distinto del implementador).
- El acta debe consignar la excepción; una excepción **no** convierte C8 en
  «acreditado con suplente»: C8 queda acreditado «con excepción ⟨ID⟩» o no se
  acredita.
- Si el propietario no la ratifica, el STOP permanece.

## 5. Criterios de aceptación (todos obligatorios)

| ID | Criterio | PASS | FAIL |
|---|---|---|---|
| C8-1 | Titular y suplente designados por escrito (o excepción ratificada) | Registros vigentes; titular, suplente y firmante A-12 final/implementador son personas distintas | Falta suplente sin excepción, o solapamiento de roles |
| C8-2 | RTO ratificado | Decisión escrita antes del ensayo | RTO implícito o ratificado después |
| C8-3 | Canal independiente | Funciona sin SSM, Roles Anywhere ni Host Agent; identidad, custodia y revocación registradas; firewall sin ampliar | Depende de `BakataProdSSMRole`/SSM; custodia sin probar; regla más amplia |
| C8-4 | Ensayo 1 (sandbox) | Con SSM enmascarado: `recover()`, install y rollback de dos releases exactas y `unmask`, todo dentro del RTO | RTO incumplido, ambigüedad de journal/puntero, estado comercial no verificado |
| C8-5 | Ensayo 2 (PROD lectura) | Acceso por el canal independiente, estado SSM y `current` leídos, sin ningún cambio | Cualquier escritura, cambio o uso de SSM en el ensayo |
| C8-6 | Acta | Firmada por titular y propietario con el contenido de F-8 | Sin firma de alguno, sin tiempos o sin revocación de credencial |
| C8-7 | Evidencia | Expediente completo y saneado (§6); sin secretos ni PII en Git | Evidencia parcial, no saneada o en Git con datos reales |
| C8-8 | Revocación | Credencial de ensayo revocada/rotada y regla de firewall verificada | Credencial vigente tras el acta |
| C8-9 | Repetición | Se repite si cambia titular, clave o regla | Cambio sin repetición |

Cualquier FAIL o INCIERTO = **C8 no acreditado**. Se corrige y se repite; no se
baja el umbral ni se reutiliza un PASS parcial.

## 6. Evidencia esperada

Al expediente privado, fuera de Git; en evidencia compartida solo resultados
saneados. Estructura **ilustrativa** (no es un esquema versionado en el
repositorio; valores simulados):

```json
{
  "act_id": "⟨ID ACT-C8⟩", "date_utc": "2026-⟨MM-DD⟩",
  "titular": "Ardi", "suplente": "⟨PENDIENTE / nombre / excepción ID⟩",
  "owner": "⟨propietario⟩", "rto_minutes": 60,
  "channel": {"type": "⟨ssh-offline-key | lightsail-console⟩",
              "identity": "⟨identidad sin PII⟩", "key_fingerprint": "⟨huella⟩",
              "firewall_rule": "⟨regla/ID⟩", "independent_of_ssm": true},
  "rehearsal_sandbox": {
    "t_mask": "…", "t_alert": "…", "t_access": "…", "t_recovered": "…",
    "t_unmask": "…", "access_minutes": 0, "recovery_minutes": 0,
    "releases": ["⟨release A⟩", "⟨release B⟩"], "verdict": "PASS|FAIL"},
  "rehearsal_prod_readonly": {
    "ssm_is_active": "…", "ssm_is_enabled": "…",
    "current_release": "⟨readlink -e⟩", "access_minutes": 0,
    "changes_made": false, "verdict": "PASS|FAIL"},
  "credential": {"revoked_utc": "…", "firewall_verified": true},
  "signatures": ["⟨titular⟩", "⟨propietario⟩"]
}
```

Reglas de lectura: `recovery_minutes ≤ rto_minutes` (y acceso dentro del plazo
que ratifique F-3); `changes_made=false` en PROD; `suplente` no vacío o con ID de
excepción; la firma de titular y propietario sobre el mismo digest.

## 7. NO-GO actual

C8 está en **NO-GO** hasta que se cumplan F-1…F-10. Motivos concretos hoy:

1. **Suplente pendiente** → STOP del enmascarado (closeout §5).
2. RTO propuesto, no ratificado.
3. Canal independiente sin probar (el nodo solo es alcanzable por SSM).
4. Ninguno de los dos ensayos realizado; sin acta.
5. 8 decisiones del propietario sin respuesta.
6. Titular Ardi no ratificado por escrito, y sin comprobación de separación de
   roles (no firmante del A-12 final ni implementador).

Consecuencias mientras dure el NO-GO: no se enmascara SSM en el sandbox ni en
PROD; la ventana A-12 no puede abrirse (`T_PRE` falla, ver
`docs/broker-unit-and-a12-window.md` §2.4.A); la unidad del broker puede
instalarse de forma inerte (AE-1) sin depender de C8. Lo único que C8 no
bloquea es la preparación documental y la instalación inerte.

## 8. Autorizaciones de C8

| Acto | Qué cubre | Qué no cubre |
|---|---|---|
| `ACT-C8-DESIGN` | Designar titular/suplente, ratificar RTO y decisiones | Abrir canal, tocar el host |
| `ACT-C8-CHANNEL` | Aprovisionar y custodiar el canal; regla de firewall acotada | Enmascarar SSM; operar en PROD |
| `ACT-C8-REHEARSAL-SBX` | Ensayo 1 en sandbox con SSM enmascarado | PROD; cualquier otro enmascarado |
| `ACT-C8-REHEARSAL-PROD-RO` | Ensayo 2, solo lectura, en PROD | Escrituras, `unmask`/`start`, restauración |
| `ACT-C8-ACTA` | Firmar el acta y registrar el cierre | Declarar acreditado el canal pull |

Pueden firmarse en una sola sesión, pero cada acto conserva su alcance y
reversión (`docs/broker-unit-and-a12-window.md` §4).

## 9. Fuentes y límites

Fuentes: `docs/host-pull-closeout-and-recovery.md` §5,
`docs/host-agent-pull-dependency-matrix.md` (C8),
`docs/host-agent-signer-accreditation.md` §2,
`docs/broker-unit-and-a12-window.md`. No se ejecutó nada (sin AWS/SSM/Docker/red,
sin BAB/BBR). Las cifras de titular (Ardi), RTO (60 min) y suplente pendiente
proceden del operador. Los IDs `ACT-…` son nombres de trabajo, y los valores
`⟨…⟩` se fijan en el acto de autorización correspondiente.

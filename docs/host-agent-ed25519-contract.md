# Host Agent — contrato técnico Ed25519 (solo contrato, sin claves)

Estado: **propuesta para decisión de A1 y del propietario**. No keys are
generated here, no se implementa criptografía nueva y no se firma nada.
Este documento fija qué firmar, con qué clave y quién verifica; la
implementación, las ceremonias y los vectores de prueba son un incremento
posterior y separado, con revisión propia.

Relación con el diseño vigente: la procedencia ordinaria del slot/aprobación
sigue siendo SigV4/TLS de escritores IAM exclusivos más Deny de bucket
(Sol §2: la PKI Roles Anywhere autentica el cliente para obtener
credenciales; una CA no firma operaciones). Ed25519 **no sustituye** eso.
Su alcance propuesto es exclusivamente ligar, con firma verificable fuera
del objeto S3, los tres actos que hoy quedan como afirmaciones sin firma:
la autorización del propietario, la atestación del verificador y la
identidad/atestación del host ejecutor. Si A1 decide que alguno no necesita
firma, se elimina de este contrato, no se firma "por si acaso".

## 1. Claves por propósito (nunca reutilizar una clave entre fines)

| Propósito (`purpose`) | Firmante | Qué atestigua | Qué NO autoriza |
|---|---|---|---|
| `owner-authorization` | Propietario (o delegado expreso registrado) | «autoricé esta operación/expediente exacto» ligando los campos de §2 | Nada por sí solo sobre la ejecución: sigue exigiendo latch/aprobación IAM y ejecutor |
| `verifier-attestation` | Verificador distinto del solicitante y del ejecutor | «revisé esta evidencia y su resultado es el declarado» (expediente Gen15, acreditación de canal, closeout de fallo) | No autoriza despliegue ni repara evidencia; `execution_authorized=false` se mantiene |
| `host-identity` | Host Agent en un host/epoch concreto | «este recibo/observación lo produjo esta identidad de host» ligando pins de slot/claim/aprobación | No es verificación de despliegue (`deployment_verified=false` se mantiene) ni prueba de salud independiente |

Cada propósito tiene su propio par de claves, su propio `key_id`, su propia
custodia y su propia lista de revocación. Una firma es válida solo para su
`purpose`; verificar con la clave de otro propósito es FAIL aunque la
criptografía valide.

## 2. Qué se firma (payload exacto por propósito)

Se firma el SHA-256 de la serialización canónica (JSON canónico ya usado
por el Host Agent: claves ordenadas, separadores compactos, UTF-8) del
objeto **sin** los campos `signature_ed25519`/`key_id`/`alg` de la propia
firma, con prefijo de dominio ASCII fijo por propósito:

```
bakata-ed25519-v1|<purpose>|<sha256hex(payload-canónico)>
```

Algoritmo: Ed25519 (RFC 8032), firma cruda de 64 bytes en base64url sin
padding; `alg` admitido en v1: solo `"ed25519"`. Campos mínimos de cada
acta firmada (la firma cubre exactamente estos, ni más ni menos):

- `owner-authorization`: `operation_id` (o `correlation_id` en Gen15),
  `type`, `parameters_sha256` o hash del expediente, `host_id`,
  `host_epoch`, `sequence`, `not_before`, `claim_before`, destino y, para
  install, generación/nonce del latch y pins de reserva. Nunca una frase
  libre como autorización: el acto es la firma sobre estos campos.
- `verifier-attestation`: `correlation_id`/`operation_id`, hash del
  expediente o del bundle de evidencia, intervalo probado, resultado por
  punto (PASS/FAIL), `execution_authorized=false` si aplica, e identidad
  del verificador registrada (fuera de la clave).
- `host-identity`: `operation_id`, `nonce`, `host_id`, `host_epoch`,
  `sequence`, `slot_version_id`, `slot_sha256`, `claim_version_id`,
  `claim_sha256`, `approval_version_id`, `approval_sha256` y, en el
  recibo, su propio estado/razón y timestamps. La observación firmada es
  la misma que lleva el recibo; firmar no la amplía.

## 3. Custodia (propuesta; decide A1/propietario)

| Clave | Custodia propuesta | Prohibido |
|---|---|---|
| Propietario | Dispositivo del propietario, offline o hardware; copia de respaldo sellada con umbral (p. ej. 2-de-3) si el propietario lo aprueba | En el host, en CI, en Git, en S3, compartida con verificador/Host Agent |
| Verificador | Persona/instancia distinta del solicitante; clave propia, custodia separada de la del propietario | Firmar su propia solicitud como verificador; vivir en el host verificado |
| Host identity | Solo en el host, en directorio no expuesto a WordPress/containers (`root` o `bakata-agent` según fase, `0600`, fuera de `/srv/bakata`); si el hardware lo ofrece, clave no exportable (en Lightsail no se presupone TPM: decisión expresa) | Salir del host, reutilizarse tras cambio de máquina/epoch, estar en el paquete instalable |

Las claves privadas nunca se copian a jobs, logs, S3 ni Git. Las públicas
sí son registrables: huella SHA-256 de la clave pública + `key_id` +
propósito + vigencia, publicada por el canal que fije el registro de
identidad (Control), recibida/verificada por fuera del objeto que se firma.

## 4. Rotación y revocación

- Rotación programada e inmediata ante sospecha, cambio de persona
  (verificador), cambio de máquina o de epoch (host). Nueva clave ⇒ nuevo
  `key_id` (`<purpose>-<generación>-<huella12>` propuesto); nunca reciclar.
- Solape: la clave saliente solo verifica firmas con `signed_at` anterior
  a la rotación y dentro de su vigencia; las anteriores a la revocación
  conservan validez histórica salvo que la revocación declare lo contrario
  con motivo. Ambigüedad temporal (sin reloj fiable) ⇒ FAIL, no cortesía.
- Revocación: lista firmada por el propietario (para host/verificador) o
  por el propio titular con registro externo (para la del propietario,
  procedimiento de recuperación decidido por él). Revocar la clave de host
  exige además suspender el epoch en Control y, en IAM, Deny/deshabilitar
  el perfil del rol expuesto — la firma no revoca sesiones AWS vivas.
- Rotar la identidad de host (clave Ed25519) y su certificado PKI
  (Roles Anywhere) son actos coordinados pero distintos: uno no sustituye
  al otro y ambos exigen re-acreditación (§3 del runbook operativo).

## 5. Verificación (reglas fail-closed, sin implementar aquí)

1. `alg` y `purpose` exactos y admitidos; `key_id` resuelve a una clave
   pública registrada para ese propósito, vigente y no revocada a
   `signed_at`.
2. Recalcular el hash canónico del payload sin la firma y verificar la
   firma Ed25519 sobre el mensaje de dominio de §2. Cualquier campo extra
   en el payload invalida la firma (esquemas cerrados, como el resto del
   Host Agent).
3. Comprobar ventana/epoch/secuencia según el tipo de acta; una firma
   válida sobre una operación caducada no resucita la operación.
4. El verificador debe ser quien no firmó como propietario ni ejecutó como
   host para ese acto (separación de personas/sistemas, no solo de claves).
5. Registrar el resultado (válida/inválida + `key_id` + huella del payload)
   sin registrar firmas reutilizables fuera de su acta ni material privado.

## 6. Lo que debe decidir A1 / el propietario (bloqueante para implementar)

| # | Decisión | Alternativas que hay que cerrar |
|---|---|---|
| D-E1 | Alcance | ¿Firma de propietario en toda aprobación, solo en install/Gen15, o solo en el expediente de recuperación? (Sol §2 hoy se apoya en IAM + Deny; ampliar el alcance exige reescribir ese supuesto con conocimiento) |
| D-E2 | Custodia del propietario | ¿Hardware, offline, umbral de respaldo? ¿Quién puede firmar en su ausencia y con qué registro? |
| D-E3 | Verificador | ¿Persona o sistema en Control? Identidad inmutable, nombramiento y rotación cuando cambia la persona |
| D-E4 | Clave de host en Lightsail | ¿Fichero `0600` custodiado, helper root que firma, o se descarta la firma de host por no haber TPM? |
| D-E5 | Formato | Congelar nombres de campo, `key_id`, prefijos de dominio y codificación con vectores de prueba que aportará quien implemente (A1) |
| D-E6 | Rotación/revocación | Plazos, canal de la lista de revocación y efecto sobre firmas históricas |
| D-E7 | Relación con PKI | Confirmar que certificado de cliente (credenciales AWS) y clave Ed25519 de host son materiales distintos, con ceremonias y revocaciones propias |

## 7. Fuera de alcance de este contrato

Generar claves o ceremonias, cifrar payloads, firmar en CI, introducir una
CA que «firme operaciones» implícitamente, usar la firma del host como
verificación de despliegue, o aceptar firmas Ed25519 donde el diseño exige
además SigV4/TLS y lectura autenticada. Ningún código de este incremento
verifica firmas: el contrato queda listo para que A1 lo apruebe o lo
recorte y para que una implementación posterior lo pruebe con vectores.

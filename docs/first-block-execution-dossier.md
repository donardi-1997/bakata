# Ejecución offline del primer bloque de claves y confianza

Estado: preparado para revisión. **No autoriza mutaciones.** Entorno: offline.
Candidato de código de referencia: `14be6b07` (sin modificaciones).
Expediente base: `docs/first-block-keys-trust-dossier.md` (2e5c0b1e).

## 1. Confirmaciones previas (las confirma el propietario)

| Requisito | Estado | Evidencia que hace falta |
|---|---|---|
| Custodios disponibles: owner, verifier, observer | PENDIENTE DE CONFIRMACIÓN | Acta con nombres/roles y disponibilidad |
| Separación de identidades (ninguna persona/clave en dos roles) | CUMPLE el contrato; confirmar designados | Registro de firmantes con huellas distintas |
| Medio de almacenamiento seguro | PENDIENTE DE ELECCIÓN | Soporte físico offline, cifrado, dos copias en ubicaciones separadas |
| Procedimiento de recuperación | DEFINIDO abajo | Prueba de restauración + prueba negativa de registro viejo |

## 2. Identidades de la ceremonia

- Owner: autoriza la operación exacta.
- Verifier: atestigua evidencia.
- Observer: firma la observación posterior al install.
- Ningún suplente designado (decisión del propietario). Una sola clave por propósito.

## 3. Procedimiento offline (sin exponer material privado)

1. Verificación del entorno: máquina offline, ausencia de red, gestor de secretos cerrado,
   registro de participantes y medio físico verificado.
2. Generación local de cada par Ed25519 dentro del medio seguro; la clave privada
   nunca sale del medio ni se imprime, registra ni transmite.
3. Exportación SOLO de claves públicas, huellas SHA-256 y metadatos (`key_id`,
   validez) a un acta firmada.
4. Construcción del registro público `owner-keys.json`, del ancla firmada y del
   `updated_at_floor`; el ancla se renueva cada 24 h con vigencia máxima 7 días y
   alertas a 48/24 h.
5. Dos copias cifradas del medio en ubicaciones separadas; checksums de los
   artefactos públicos en `SHA256SUMS`.
6. Destrucción/limpieza de temporales y verificación de que no queda material
   privado en logs, Git ni expedientes compartidos.

## 4. Procedimiento de recuperación

Restaurar el conjunto de custodia desde una copia y exigir: ancla del propietario,
floor no regresivo, época del Host firmada y registro cotejado con los pins de
Control. Prueba negativa obligatoria: un registro anterior restaurado debe ser
rechazado (`owner-trust-stale-epoch` o equivalente) y nunca rehabilitar una clave
revocada. La restauración se ensaya offline antes de instalar en host.

## 5. Evidencia de cierre esperada

- Acta firmada con participantes, huellas públicas y propósito.
- `owner-keys.json`, ancla y floor (solo datos públicos).
- `SHA256SUMS` de los artefactos públicos.
- Transcripción de la prueba de restauración y de la prueba negativa.
- Confirmación de que no se exportó material privado.

## 6. Autorizaciones pendientes del siguiente bloque

1. Instalar el conjunto de custodia en el host (mutación de custodia del Host).
2. Crear CA, hoja del broker, trust anchor y perfil Roles Anywhere (mutación AWS).
3. Crear/actualizar roles IAM y trusts destino (mutación AWS).
4. Desplegar guards del bucket y sesión del latch (mutación AWS).
5. Habilitar unidades del broker y ventana de acreditación A-12.

Ninguna de estas se ejecuta en este bloque. Cada una se pedirá delimitada y por separado.

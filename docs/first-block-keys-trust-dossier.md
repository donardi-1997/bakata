# Primer bloque de claves y confianza — expediente para autorización específica

Estado: diseño ratificado con ajustes (2026-12-18). **No autoriza mutaciones.**
Candidato de código: `14be6b07` (Full CI run 50309840182, success). No se modifica.
Base del plan: `docs/accreditation-window-plan.md` (e4bc9184).

## 1. Alcance

Preparar, sin ejecutar: ceremonia de claves Ed25519 (owner, verifier, observer),
registro del propietario con ancla firmada y `updated_at_floor`, custodia, rotación
y revocación, y PKI del broker con trust anchor/perfil Roles Anywhere.

## 2. Inventario de identidades

| Identidad | Propósito | Estado |
|---|---|---|
| Owner Ed25519 | autoriza la operación exacta | no aprovisionada |
| Verifier Ed25519 | atestigua evidencia | no aprovisionada |
| Observer Ed25519 | firma la observación del closeout | no aprovisionada |
| Registro owner + ancla + floor | confianza y anti-rollback | contrato existe, sin claves |
| Hoja PKI `CN bakata-host-agent-broker-bakata-prod-4gb` | sesión base del broker | propuesta |
| `BakataHostAgentBroker` + destinos Poller/Executor | sesiones estrechadas | propuesto, `activation:false` |
| Dispatcher, approval, slot-writer, closeout, receipt-publisher | escritores Control | propuestos |

## 3. Custodia, rotación y revocación (ajustes ratificados)

- **D-E1**: firma del propietario obligatoria; rutina delegada a un suplente con
  autorización acotada, sin debilitar actos críticos.
- **D-E2**: custodia hardware 2-de-3 condicionada a evaluación de viabilidad y
  coste; no es requisito aún. Mientras, custodia offline con umbral lógico.
- **D-E3**: verificador, ejecutor y publicador con identidades y claves separadas.
- **D-E6**: renovación del ancla cada 24 h, vigencia máxima 7 días, alertas a 48 h
  y 24 h; evidencia histórica conservada y separada de la autorización vigente.
- **D-5**: sin `PermissionsBoundary` por ahora; justificación en el expediente IAM.
- **D-9**: retención 365 días para registros terminales; estados inciertos se
  conservan hasta reconciliación.
- **D-11**: socket 0660 con grupo dedicado si el contrato del broker lo permite.
- **D-18**: ventanas temporales consistentes entre broker, cliente, S3,
  aprobación, latch y closeout, con tests cruzados.

## 4. Clasificación de los ajustes

| Ajuste | Clase | Acción mínima |
|---|---|---|
| D-E1 | Operativo + decisión | Definir suplente y límites; la firma sigue obligatoria |
| D-E2 | Decisión | Evaluar 2-de-3 hardware; no obligatorio |
| D-E3 | Operativo/organizativo | Nombramientos separados; test de independencia si aplica |
| D-E6 | Operativo + código | Cadencia 24 h/7 d con alertas y separación histórica |
| D-5 | Documental | Justificar ausencia; reevaluar si cambia el modelo de roles |
| D-9 | Operativo/config + decisión | Lifecycle 365 d; conservar inciertos; decidir compactación |
| D-11 | Código + operativo | 0666→0660 si es compatible; definir grupo dedicado |
| D-18 | Código/pruebas | Tests de consistencia temporal entre componentes |

## 5. Cambios propuestos para revisión (no aplicados)

- `infra/host-agent/broker-base-signer.template.json`: completar placeholders de
  trust anchor y profile ARN.
- `infra/host-agent/bakata-host-agent-broker.proposed.json`: mantener
  `activation:false`.
- Propuestas IAM existentes (pull-session broker, approval, fence, dispatcher,
  closeout) y guards de `storage-template.json`: revisar, no desplegar.
- `docs/host-agent-ed25519-custody.md`: actualizar con D-E6 (24 h/7 d) y D-E2.

## 6. Evidencia disponible en 14be6b07

Ed25519 67 tests OK; broker STS 97 OK (15 skips de plataforma); release policy
8 OK; los 6 JSON de propuestas válidos. Nada de esto acredita AWS real.

## 7. Autorización específica solicitada

Ratificar este expediente y los ajustes clasificados como operativos/documentales.
No autoriza: crear claves reales, roles, trust anchors, perfiles, cambios de
bucket policy, sucesión Gen16 ni enmascarado de SSM. Cada mutación se pedirá
delimitada por separado.

## 8. Criterios de STOP

- Cualquier intento de usar claves reales o de escribir en AWS/GitHub/PROD.
- Evidencia no ligada al SHA 14be6b07 para el código.
- Registro restaurado desde respaldo que rehabilite una clave revocada.
- Ambigüedad en custodia, huellas o identidad de firmantes.

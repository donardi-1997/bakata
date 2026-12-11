# BCS async plane (optional, inactive by default)

`serverless.yaml` prepara el plano asíncrono opcional de Bakatá Customer
Service. **No está desplegado.** Con el parámetro por defecto
`Activation=false`, CloudFormation no crea ningún recurso: todas las
definiciones tienen `Condition: IsActive`.

## Por qué solo estos servicios

| Servicio | Necesidad demostrable |
|---|---|
| SQS + DLQ | Retención, reintentos acotados y recuperación de fallos del outbox |
| DynamoDB | Idempotencia/deduplicación por clave con TTL, cifrado y PITR |
| Lambda | Worker acotado (concurrencia reservada 5, timeout 30 s, 512 MB) |
| CloudWatch | Una alarma de mensajes en DLQ; logs con retención de 30 días |

No se incluyen API Gateway (WordPress ya recibe el webhook firmado),
EventBridge (WP-Cron ya agenda), SNS (la alarma usa un topic existente
opcional) ni Secrets Manager (la configuración vive en `wp-config`/entorno).
Añadirlos sin necesidad demostrable violaría la restricción de costos.

## Validación local

```powershell
python scripts/test_bcs_serverless_template.py
```

El contrato verifica: activación por defecto falsa, cero recursos con los
valores por defecto, servicios justificados, IAM de mínimo privilegio sin
comodines, colas cifradas con DLQ acotada, tabla idempotente protegida,
worker con capacidades comerciales apagadas y ausencia de secretos.

## Procedimiento de activación (requiere autorización explícita)

Precondiciones:

1. Plan GO/NO-GO aprobado (`docs/bcs-go-no-go.md`).
2. Artefacto Lambda inmutable publicado en el bucket aprobado y su SHA
   registrado.
3. Cuenta AWS, región y presupuesto aprobados; alertas y SNS decididos.
4. Revisión de seguridad del template y del artefacto.

```powershell
aws cloudformation deploy `
  --stack-name bakata-bcs-async-sandbox `
  --template-file infra/bcs/serverless.yaml `
  --parameter-overrides `
    Activation=true Environment=sandbox `
    LambdaCodeS3Bucket=<bucket> LambdaCodeS3Key=<key> LambdaCodeS3ObjectVersion=<version> `
  --capabilities CAPABILITY_NAMED_IAM
```

Sin `Activation=true` el comando solo crea un stack vacío; no es una
activación. El stack no despliega la aplicación WordPress ni el número de
WhatsApp.

## Desactivación y recuperación

- Apagado lógico: vaciar/redirigir la cola y detener el event source mapping,
  o desplegar `Activation=false` (CloudFormation elimina los recursos de este
  stack).
- La DLQ conserva mensajes no procesados 14 días; revisarlos antes de borrar.
- La tabla DynamoDB usa `DeletionPolicy: Delete` en sandbox. En producción se
  requiere `Retain` y protección de eliminación (cambio explícito y revisado).

## Costos

A 10.000 conversaciones/mes el plano completo cuesta centavos de USD según
`docs/bcs-cost-model.md`; el riesgo principal es la operación innecesaria, no
el precio. Las alarmas (USD 0.10/alarma-mes) son el único costo fijo con
volumen cero.

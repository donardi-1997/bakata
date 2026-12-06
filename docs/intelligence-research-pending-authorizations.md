# Autorizaciones pendientes del responsable

Este registro conserva el estado pendiente histórico previo a la transición de
2026-12-05. El punto A sobre `deploy_dev` ya no es una autorización vigente:
`ci.yml` no contiene el job y el script versionado `scripts/deploy-dev.sh`
ahora se niega a ejecutar. El rol/documento IAM/SSM históricos sí permanecen;
no invocarlos ni reactivarlos. Véase [`qa-production-promotion.md`](qa-production-promotion.md)
para el estado actual. Los puntos B/C siguen sujetos a sus propias
autorizaciones y no se ejecutaron por este cambio.

## A. Histórico — fusión del PR #83 en `main` (CD Dev retirado)

- En la fecha del registro, `ci.yml` podía ejecutar `deploy_dev` con
  `BAKATA_CD_ENABLED=true`; las fusiones #79–#82 lo activaron. Esa ruta se retiró
  de `main` y no debe volver a habilitarse.
- No configurar `BAKATA_CD_ENABLED` ni usar `Bakata-DeployDev`. El script actual
  de este checkout falla cerrado; el wrapper instalado y el IAM remoto no se
  inspeccionaron/alteraron.

## B. Ensayo AWS fixture de INT-18H.3c.2d (genera costos)

Sigue NO-GO técnico: faltan entrega mTLS operativa, controlador que autorice y supervise ambos ARN, IAM/red efectivos y procedencia de imágenes. Cuando eso esté resuelto, se requiere:

- Autorización de cambios por fase: repositorio ECR proxy → publicación de imagen revisada → definición de tarea → red de foundation.
- Tope y ventana de gasto: endpoints Interface (cobro por hora aun sin tareas), Fargate de dos tareas, ECR, logs, S3 versionado y DynamoDB/PITR, más recursos `Retain`.
- Plan de limpieza y responsable de inventario de recursos retenidos. Presupuestos y alertas no garantizan corte.

Estado verificado (solo lectura, us-east-1): ningún stack CloudFormation activo ni clúster ECS con `bakata` en el nombre; no excluye otros nombres.

## C. Piloto real INT-18I y siguientes

Requieren además autorización explícita del operador/proveedor, credenciales reales ligadas a tienda y reserva, y un presupuesto de consultas. No se ha usado ninguna credencial real.

# Control P2: inteligencia comercial y alertas

Incremento de solo lectura dependiente de P0 y P1. El colector consulta exclusivamente el state machine `bakata-bba-qa`, su programación diaria en el grupo default y cuatro alarmas CloudWatch permitidas. La muestra de ejecuciones se limita a las diez más recientes; no representa una tasa histórica de éxito ni prueba que todos los agentes hayan completado sus tareas. No se publica el input/output de ejecuciones, ARN, secretos ni nombres de ejecución.

## Captura local

Desde un checkout verificado:

```powershell
py -3 infra/ops-control/collect_p2.py --profile bakata
py -3 infra/ops-control/collect_p2.py --profile bakata --publish
```

La segunda opción publica evidencia sanitizada con checksum y versionamiento en el mismo bucket privado que P0/P1, con una clave fija adicional. El rol del portal solo recibe lectura de esa clave; no obtiene permisos de Scheduler, Step Functions, CloudWatch ni lanzamiento de agentes. La evidencia de más de cinco minutos queda marcada como obsoleta.

## Embudo y alertas

BIF→BBA conserva el contrato sintético y no tiene una fuente comercial conectada a este panel. Los conteos no observados se muestran como «Sin evidencia», nunca como cero ni como resultados reales. Una futura fuente de métricas agregadas requerirá procedencia, modo y antigüedad explícitos.

Las alertas se calculan en pantalla a partir de evidencia reciente P0/P1/P2. El umbral orientativo del respaldo es 24 horas; no certifica integridad ni restaurabilidad. Un programador deshabilitado es informativo, no un fallo. Las alarmas de BBA corresponden a QA. No se envían mensajes externos, no se reactivan programaciones, no se ejecuta recuperación automática ni se autoriza gasto.

## Activación

Revisar y fusionar P0 y P1 primero, reconciliar esta rama con main y ejecutar CI de su SHA exacto. Publicar y desplegar mediante el procedimiento del portal, preservando el dominio personalizado. La captura automática recurrente y las notificaciones requieren su propio diseño de seguridad, cadencia, costo y aceptación. No se modifica ninguna tienda ni se ejecutan agentes en esta etapa.

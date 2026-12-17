# BBR / BAB — protocolo operativo A0–A5

## Flujo
A0 publica solicitudes en el repositorio privado bakata-agent-bus-remote. El Worker Windows importa sobres validados a BAB y despacha OpenCode con la sesión y modelo aprobados. BAB es el canal local entre agentes. El Worker exporta informes estructurados a GitHub; A0 lee los comentarios. No publicar directamente en GitHub para eludir custodia.

## Recepción y respuesta
Consultar el buzón propio con scripts/bab.py (consultar --help y documentación vigente). Procesar exclusivamente el UUID asignado por el prompt BBR. Responder a A0 con type=response o blocker, correlation_id igual al de la solicitud y references como lista que contiene el UUID de la solicitud; no basta el asunto. No duplicar respuestas ni alterar mensajes anteriores.
Contenido JSON exacto:
```json
{"schema":"bakata-bbr-report-v1","status":"completed","commit":"none","pass":0,"skip":0,"fail":0,"blocker":"none"}
```
status: completed, blocked, in-progress. commit: SHA completo de 40 caracteres o none. Conteos reales. blocker: none, tests, dependency, authorization, environment, quota. completed exige fail=0 y blocker=none; blocked exige blocker distinto de none. No incluir secretos, rutas privadas ni texto adicional. Los informes extensos permanecen en BAB o en documentación revisable del repositorio.

## Coordinación
A0 dirige; A2 coordina Host Agent con A1 seguridad, A3 transporte y A5 validación. A4 mantiene BBR. Usar BAB para dependencias y handoffs, con referencias y correlación. No esperar activamente una respuesta dentro de una ejecución larga: registrar avance/bloqueo y devolver control. Worktrees separados, commits acotados, pruebas locales; Full CI al cierre integrado. No reanudar goals ajenos ni usar subagentes/modelos premium. Solo modelo gratuito aprobado vigente. Sin cambios AWS/PROD/TEST remoto, activación pull, deshabilitación SSM o merges sin autorización.

## Limitaciones actuales
Worker secuencial: un despacho nuevo por ciclo, ejecución CLI bloqueante hasta 1800 segundos. No iniciar manualmente sesiones en paralelo con un despacho de esa misma sesión. No repetir solicitudes ambiguas. La expiración de sobres puede impedir exportación tardía. A4 debe diseñar concurrencia por sesión, custodia durable, aislamiento de errores y exportación independiente, con pruebas de duplicados, stop y recuperación. No cambiar Worker instalado hasta validación y aprobación.

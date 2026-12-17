# BBR MVP — cierre de mantenimiento A4 (2026-12-17)

Base operativa: candidato `74dd6c6b` (rama `chatgpt/bbr-mvp`), en worktree
independiente. No se modificó el Worker instalado ni se fusionó nada.

## Entregado en esta rama de mantenimiento

| Incremento | Evidencia |
|---|---|
| Respuesta a solicitud expirada: la custodia del reply permite publicar una sola vez después de que expire el sobre de A0, y el replay no duplica | `de8ee5c6`, suite completa 204 tests OK (16 skip) |
| Publicación concurrente: espera real al lock compartido de exportación de otro agente, y rechazo de una intención de exportación conflictiva sin sobrescribirla | `cf3a9635`, suite completa 206 tests OK (16 skip) |
| Diagnóstico por agente (`scripts/bbr_diagnostics.py`): solicitudes, respuestas, acks, bloqueos, handoffs, despachos, intenciones de exportación, recibos y pendientes por agente; archivos de custodia inválidos se ignoran sin contarse; salida JSON acotada, sin contenido de mensajes ni credenciales | `test_bbr_diagnostics.py` |

## Reglas respetadas

- Solo el modelo gratuito autorizado; sin subagentes ni modelos premium.
- Sin AWS, PROD, TEST remoto, activaciones, despliegues, merges ni Full CI.
- Worktree separado, pruebas locales, sin sobrescribir trabajo ajeno.

## Pendiente y dependencias

- Referencia A0 «#14» no disponible en el buzón BAB local: hace falta su UUID o
  contenido si vive en el repositorio remoto de A0.
- Cierre MVP: este documento lo propone; la aprobación es de A0.

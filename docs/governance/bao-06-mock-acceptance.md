# BAO-06B–F — aceptación sintética (sin servicio)

`scripts/test_bao_hub_mock.py` es un banco de aceptación determinista y
stdlib-only. No implementa una API, worker, adaptador OpenCode/Codex,
dashboard, repositorio durable, migraciones ni conectores. Usa estado efímero
en memoria y un SQLite temporal solamente para probar serialización de
reservas de presupuesto. No hace red ni llamadas de modelos; el gasto externo
es cero.

Casos cubiertos: DAG y ciclos; transiciones permitidas; cola con idempotencia,
leases y límite de reintentos; aprobación ligada a revisión/hash de alcance;
RBAC; auditoría saneada; pausa y cancelación; reserva concurrente atómica.
Estos resultados validan invariantes del diseño, no aceptación operacional,
seguridad de sandbox ni cumplimiento de REL-01.

```sh
python scripts/test_bao_hub_mock.py
```

06B–F siguen bloqueados para implementación real hasta superar REL-01,
autorización específica, aislamiento revisado y aceptación humana.

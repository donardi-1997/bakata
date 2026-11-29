# INT-18L.1 — Auditoría de preparación del piloto (NO-GO)

Revisión estática del head de07dab, 3 workflows aprobados: Foundation 46263557922, Retention scale 46263557930, Chromium 46263558011. La validación corresponde a laboratorio sintético, no a infraestructura desplegada ni autorización de proveedor.

| Frontera | Evidencia | Dictamen |
|---|---|---|
| Transporte | research_proxy.py main exige dos flags y usa dial loopback sintético; mTLS local probado | Solo fixture; CONNECT no permite verificar método/path HTTP cifrado interior |
| Credenciales | contrato intelligence-research-mtls-delivery-contract.md; entrega local de paquetes separados | Falta entrega por run, control IAM/KMS y retirada comprobada en entorno objetivo |
| Trabajador | infra/research-worker/run-fixture.sh y research_worker.coordinate: store 7, dos páginas, 13 productos, canary | No es runner de piloto real; no usar token productivo |
| Censo | research_local_census.py: 10 páginas/ventana, 2.000 páginas, 10 filas/página; 10 s pausa | No integrado al trabajador; 20.000 filas es techo sintético, no cobertura |
| Evidencia | reserva durable previa, hash/version, recuperación sin repetir consulta, tests de caída | Aún falta reconciliación ante respuesta ambigua y fallos del entorno objetivo |
| Programador | importa censos cerrados, 6–24 h, hasta 4 slots, supervisor local 120 s | No inicia captura; muerte host/parent SIGKILL no garantiza detener hijo |
| Datos | benchmark 100k y compactación ~30%, QA HTML y calidad verdes | No rendimiento ni calidad del proveedor; 512 MiB/100 rondas, no promoción de copia |
| Infraestructura | foundation, proxy-task, pair-controller, watchdog: flags Enable predeterminados false | Declaraciones estáticas, no evidencia de estado real ni ausencia de costos si alguien despliega stack |
| Autorización | no hay aprobación expresa para consultas reales en esta etapa | NO-GO |

Advertencias: el antiguo CLI dropify_capture.py acepta wrapper revisado y alcance explícito; no es una frontera de aislamiento ni debe usarse para el piloto. La política CONNECT solo delimita destino, no método/ruta dentro del túnel. No asumir que una respuesta terminal prueba cobertura, que precio base es costo, ni que una ausencia es baja. No ampliar límites para alcanzar 100k. No obtener credenciales reales ni desplegar AWS.

Guard estático `python3 scripts/research-pilot-readiness.py`: verifica inventario de ocho flags en cuatro plantillas, default false y ausencia de ECS Service/Lambda URL/Scheduler Schedule; prueba mutaciones. Es un control estrecho y no un escáner IAM ni prueba del estado de cuenta. Siempre reporta NO-GO, incluso cuando pasa. No sustituye revisión humana. CI independiente sin credenciales ni llamadas a AWS. Próximo: diseñar contrato de autorización de piloto y adaptar el trabajador a un ensayo multiventana sintético de alcance reducido, sin abrir egress real. Solo después de pruebas negativas y revisión separada se podría solicitar autorización explícita de entorno y proveedor.

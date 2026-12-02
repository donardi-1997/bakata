# Consolidación RC2 + BQI + CD — 2026-12-02

Base main 0a7b7e8bdaf95ad6a48e570a790a908cf36f6030.
Fuentes: #138 1e46ca572641993b69cf5b96567da286f27f5f2e, #147 a491453ed10748a72d5d0880b836550b478f5bb6, #148 421b7f597859ca86f99843f3a8731fb33d3a7559.
Conserva las tres historias como padres, los 28 archivos BQI (incluida la
evidencia de aprobación y ajustes watchdog de la última revisión), RC2 y
documentación CD. Único solapamiento: ci.yml combina el job checks completo
de RC2 con trigger manual y deploy_dev de #148. No se desactiva ninguna prueba.

## NO-GO para merge/deploy y provisionamiento hasta revisión

RC2 cambia MariaDB oficial por una imagen de tercero fijada por digest.
Atestación, Scout y ensayo sintético constan en RC2; falta aprobación de
Seguridad, revisión del proceso fuente/build y recuperación compatible del
volumen real. WP-CLI cambia a build local derivado. El wrapper instalado
de Lightsail no tiene rollback real ni actualiza su código automáticamente.
Merge a main con ambos opt-ins activos puede desplegar inmediatamente.
No fusionar hasta aprobar runtime y ventana de despliegue o acordar
suspensión controlada de CD. No cambiar variables sin autorización.

## BQI activación pendiente

- CI combinado, IAM final, Access Analyzer/simulación, GitHub environments
  con revisores, roles exclusivos QA, AMI y aprobación del digest.
- Presupuesto: BQI documenta techo USD 50, avisos USD 40/50; objetivo
  operativo previo USD 5–9. Alertas no son límite duro; verificar aprobación
  y destinatario. No provisionar en este PR.
- DNS manual solo qa.bakata.store, SSM, TLS, backup y restore aislados.
- BQI requiere SHA en main con Foundation y Dropify catalog CI exitosos
  para ese SHA. Catálogo solo tiene trigger PR por paths y dispatch manual.
  Ejecutar manualmente sobre el SHA exacto de main después de integración;
  no reutilizar evidencia de otro SHA. Comprobar resultado terminal SSM,
  no solo aceptación de comando.
- BQA/BPG siguen pendientes. Mercado Pago elegido y cuentas de prueba
  reportadas por propietario, sin inferir compatibilidad ni pago exitoso.
  Dropify en cuarentena; no abrir webhooks, pagos, mensajes o despachos.
- Legal/catálogo: identidad del vendedor, costos, stock, margen, logística,
  derechos de imágenes, políticas finales y autorización pendientes.

## Siguiente lote

#137 alertas de backup y #140 auditoría SEO comparten documentación con RC2.
#149 incluye #140 y cambios de ci.yml: revisar juntos para no duplicar.
#145 BCI genera shadow desde ci.yml anterior: regenerar y revisar permisos
BQI antes de combinar, sin autorizar OIDC genérico.
#146 BTH guard exige digest y rechaza build local; RC2 introduce
bakata-wp-cli:7.1.5 con build fijado. Adaptar guard al Dockerfile exacto y
validar ambos modos antes de integrar. BAO #139–144 no bloquea piloto comercial.

No cerrar PR fuente ni habilitar auto-merge hasta validar el candidato
y aprobar estrategia. No modificar main, AWS, IAM, DNS, pagos o datos.

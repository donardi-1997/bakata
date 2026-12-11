# Escalamiento selectivo a descubrimiento asistido (fixtures)

La política deterministic-first-fixture-v1 evalúa un journal cerrado y la
solicitud exacta vigente mediante la misma proyección que usa el firmante.
No acepta contadores sueltos, no necesita clave de firma, no llama a
AgentCore/Bedrock y no cambia el consumidor piloto. El resultado es una
recomendación de revisión, no una orden, claim ni transición comercial.

Precedencia:
1. Fuente bloqueada, error, incertidumbre o no intento: hold-source-review.
2. Menos de dos fuentes exitosas: review-deterministic-coverage.
3. Diferencia de precios declarados COP >= 50% del mínimo, o discrepancia
   entre registros de la misma URL: review-reference-discrepancy.
4. Dos fuentes con referencias probables: review-existing-references.
5. Si quedan menos de dos fuentes con referencias, y hay dos fuentes
   exitosas, considerar descubrimiento adicional solo si no existe intento
   anterior y el cupo observado del piloto no está agotado.
   Sin cupo o con intento previo: hold-pilot-unavailable.
   En otro caso: consider-discovery-review.

Los dos umbrales (dos fuentes y relación 3/2 de precios) son heurísticas
conservadoras de ensayo; no se han calibrado con datos comerciales.
Una respuesta vacía es válida, no prueba ausencia de mercado.
El precio y la disponibilidad ausentes se indican como motivos de revisión;
no justifican por sí mismos una llamada a IA: el piloto AgentCore solo
devuelve referencias no verificadas. No hay equivalencia, demanda,
cobertura, ranking ni valor de mercado certificados. Dos dominios no son
prueba de vendedores independientes. La política no busca otras fuentes
ni evita restricciones del proveedor.

El cupo suministrado debe coincidir con el contrato de vida del piloto
(3 intentos, incluidos reservados e inciertos). Es observación de fixture,
no lectura autoritativa ni lock; el estado real exige revalidación y
reserva previa del consumidor existente, junto con autorización explícita,
custodia, presupuesto, términos y transporte aprobados. No conectar esta
política al worker vivo antes de un contrato distinto. No scheduler,
persistencia ni incremento de cuota. Los resultados contienen vínculo,
contadores, decisión y motivos sin títulos, URL o contenido de respuesta.
Pruebas de journal real desechable: suficiencia, vacío, bloqueo, cuota,
intentos previos, precios, datos ausentes, binding y caducidad.

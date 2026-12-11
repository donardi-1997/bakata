# Interfaz local de revisión ciega

Desde un checkout revisado y una carpeta privada, generar una página HTML a partir del pool exacto:

    PYTHONPATH=services/intelligence python3 -m intelligence.semantic_review_ui --packet /ruta/privada/pool.json --output /ruta/privada/review.html

Abrir el HTML local en un navegador sin extensiones no confiables. No requiere servidor, red, dependencias web ni almacenamiento del navegador. No contiene rankings ni puntuaciones; contiene títulos, tienda e identidades del pool y por ello es privado. No publicar ni enviar a terceros. Exportar etiquetas periódicamente y verificar la descarga. Puede reanudarse importando un JSON del mismo hash de paquete; las etiquetas no guardadas se pierden al cerrar. El aviso de salida es una ayuda, no garantía. El reporte original debe utilizar exactamente los bytes del pool. Una etiqueta incierta y una ausente no se cuentan como negativas. El score existente recibe directamente el JSON descargado.

La muestra services/intelligence/examples/semantic-review-exploratory-queries.json contiene 50 consultas propuestas sin aliases (15 ES, 15 EN, 10 PT, 10 DE), distribuidas en 15 familias de productos, con un contraste de capacidad. Es un conjunto exploratorio ficticio, no evidencia de ventas o demanda, ni un holdout. Revisar y congelar la lista antes de observar resultados. Para evaluación independiente usar nuevas familias, no traducciones de estas mismas familias. No garantiza que existan equivalentes. No fabricar negativos ante ausencia de evidencia.

El HTML usa CSP restrictiva, datos escapados y DOM textContent. La proyección elimina rankings del documento; el operador aún puede consultar el pool original, por lo que el cegamiento no es verificable. No se autentica al revisor. No contiene botones de compra, publicación o aprobación. Las pruebas Python verifican proyección, compatibilidad de etiquetas y escape; la interacción real del navegador requiere validación adicional.

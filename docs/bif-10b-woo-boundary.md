# BIF-10B — Frontera de importación WooCommerce (CI aislado)

BIF-10A pasó cinco workflows en bdd1b57. BIF-10B agrega aceptación a la misma
tarea Foundation "Intelligence approved draft" existente; no agrega workflows.

fixture-bif-experiment.py construye un censo sintético cerrado, lo importa en
historia privada, ejecuta BIF completo y prepara una propuesta de experimento
rentable bajo supuestos explícitos. Usa ID externo 96 y precio hipotético igual
al del fixture aprobado independiente para probar que coincidencia de ID, precio
y rentabilidad no confiere autorización. No crea una decisión ni une archivos
comerciales. Todos los archivos SQLite son temporales. Se exige CI fixture flag.

El test WP-CLI existente, solo localhost y con administrador de CI:
1. Rechaza actor no autorizado y digest incorrecto (pruebas previas).
2. Rechaza preview BIF completo y el borrador BIF envuelto como plan con hash
   canónico correcto, aun con resultado de campaña favorable y presupuesto
   hipotético suficiente. Comprueba que número de productos y recibos de
   importación no cambia.
3. Crea un borrador usando exclusivamente approved_draft.prepare y DecisionLedger
   del fixture aprobado independiente. Comprueba exactamente un producto y un
   recibo nuevos, draft, hidden, sin precio/stock vendible, no purchasable,
   sin backorders, categoría válida y referencia a decisión.
4. Rechaza repetición sin duplicar filas ni recibos.

No se modifica ApprovedDraftSandbox, WooDraftImporter, DraftPlanner ni
DecisionLedger. No hay conversión de BIF sintético a decisión comercial.
No producción, red, campañas, pagos, despliegue ni recursos AWS.
CI pendiente; aceptación en navegador y conexión observada siguen pendientes.
BIF-11 debe preservar decisiones autenticadas y separar revisión de ejecución.

# Imagen Docker independiente para piloto Dropi

`live.Dockerfile` usa bases por digest del runtime existente, contexto
mínimo del builder auditado, usuario 33:33, PHP CLI y extensión SQLite3
obligatoria. No incluye el sandbox fixture ni el plugin comercial activo.
El empaquetador exige digest de ZIP WooCommerce para variante live;
en CI ese digest se calcula del ZIP descargado, no equivale a una huella
independientemente aprobada para producción. Antes de publicar se debe
fijar y revisar el artefacto Woo y la procedencia de la imagen.

Entrypoint: `bootstrap` (solo DB nueva de investigación, instala WP,
activa plugins y crea tabla de credencial VACÍA); `doctor` (versiones,
identidad, HTTP denegado antes de armar, sin productos/pedidos/credencial);
`page` (requiere ledger fijo y autorización; ejecuta script de #212).
El password de la DB independiente se monta en archivo privado de 64 hex,
no se reutiliza configuración comercial. Admin de bootstrap es generado
y desechable, no token proveedor. No hay listener HTTP.

Smoke hosted: red Docker interna, DB dedicada fijada por digest, raíz
read-only, sin privilegios ni puertos publicados. Cero token Dropi.
Verifica arranque y denegaciones; no ejecuta una página con token ni prueba
el egress real. No publicar/ejecutar en AWS hasta validar exacto CI,
entrega privada de credencial, permisos del ledger read-only, identidad
de DB y launcher, egress de red real, deadline y recuperación. El gate
PHP no constituye aislamiento de red. No alterar entornos fixture ni
WordPress comercial. El entrypoint es candidato, no control contra un
operador Docker privilegiado.

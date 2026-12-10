# BCS — Verificación funcional y visual con OpenCode Browse (2026-12-10)

Entorno: sandbox aislado del Developer Toolkit `bakata-sbx-9d72cd-control` en
`http://localhost:19104`, WordPress 7.1.5 + WooCommerce 11.3.1 + Bakatá Core,
configuración determinista (sin Bedrock). Navegador Chrome conectado
(`chromeConnected=true`, relay 0.4.0). Grupo de pestañas exclusivo:
**Bakata-A5** (solo pestañas abiertas por A5; no se tocaron pestañas de A4/A6).

No se capturaron cookies, tokens, contraseñas ni cuerpos HTTP sensibles. La
sesión del sandbox se autenticó con intervención del operador (handoff); A5 no
recibió las credenciales.

## Resultados esperados vs observados

| Comprobación | Esperado | Observado | Estado |
|---|---|---|---|
| Storefront | Home renderiza | Hero, buscador, categorías vacías y destacados vacíos | OK |
| Consola del storefront | Sin errores propios | 404 de `plus-jakarta-sans.woff2` e `inter.woff2` (assets del tema ausentes en el sandbox) y jQuery Migrate 3.4.1 | Incidencia real de assets del tema, ajena a BCS |
| Bandeja BCC | Secciones nuevas visibles | Bandeja (1), detalle con modo/asignación, cola IA, Estado operativo, Sandbox Meta con los 6 requisitos faltantes por nombre, Configuración (IDs Meta, tono, horario, escalamiento), Conexión WhatsApp 0/8, FAQ, Plantillas, Privacidad | OK |
| Alta de etiqueta | Persistir y mostrarse | Formulario enviado → fila `CO.b… · vip`; DB `tags=vip`; auditoría `contact.tag.add` | OK |
| Filtro por etiqueta | 1 con `vip`, 0 con otra | `tag=vip` → 1; `tag=otra` → Bandeja (0) | OK |
| Búsqueda | Encuentra por nombre | `q=Cliente Browse` → 1 | OK |
| Consola del admin | Sin errores | Solo jQuery Migrate | OK |

## Evidencias conservadas

- Capturas sanitizadas (locales, no versionadas para no añadir binarios):
  `%TEMP%\bcs-browse-home.png` (storefront) y `%TEMP%\bcs-browse-admin.png`
  (bandeja completa, 1585×3975).
- Snapshot estructurado de la bandeja con todas las secciones.
- Consulta de persistencia: `SELECT tags FROM wp_bcc_contacts WHERE id=1` →
  `vip`; auditoría `contact.tag.add` sobre el contacto 1.
- No se expuso ningún secreto en capturas, red o consola.

## Límites

- El sandbox es desechable y se destruyó al terminar (solo el proyecto propio
  `bakata-sbx-9d72cd-control`).
- No se modificó PROD/TEST ni se activaron proveedores.
- La vinculación real con Meta sigue requiriendo credenciales del operador.

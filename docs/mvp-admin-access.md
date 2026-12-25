# MVP — acceso administrativo convencional, antes del lanzamiento

> **Histórico.** Se instaló y luego se amplió con la vitrina: [production.md](production.md). El guard que describe sigue vigente.

PROD conserva prelaunch estático para visitantes y WordPress en loopback.
El dueño eligió priorizar primera venta y aplazar túneles obligatorios,
SSO y portal de identidad. Se conserva el administrador restaurado;
no crear cuentas ni cambiar contraseñas sin necesidad.

Auditoría 072d101d-173a-4a46-af4b-9a3074ceb5a4: un administrador,
Woo coming_soon=yes/store_pages_only=no, registro/checkout invitado
deshabilitados, siete gateways apagados, cuatro constantes de protección
activas. SSM 71a3d8ff-390b-489f-83a2-4232cfdf4da7: 16 hooks AJAX nopriv,
incluidos import y checkout. No abrir admin-ajax sin control de usuario.

## Cambio propuesto (no instalado)

- Nuevo vhost bakata-prod-mvp-admin.conf: preserva listeners separados,
  root estático y ACME; permite login con rate limit, lista acotada de
  scripts de administración, assets de código y REST. No permite storefront,
  uploads públicos, instalador, XML-RPC, cron, checkout ni PHP arbitrario.
- MU plugin bakata-mvp-admin-guard.php usa autenticación y manage_options
  de WordPress, no presencia de cookie. Rechaza AJAX/admin-post/async-upload
  anónimos y no administradores; conserva redirect normal a login. REST
  preserva errores de autenticación y requiere administrador; deshabilita
  application passwords durante prelaunch. Los nonces/capabilities propios
  de WordPress/plugins siguen vigentes. No autoriza comercio.
- La previsualización completa de tienda y archivos subidos sigue privada.
  Algunas pantallas que necesiten rutas no incluidas pueden requerir ajuste.

## Aceptación operativa

Full CI del SHA exacto. Prueba fixture PHP y sintaxis Nginx en scratch.
Antes de cambiar vhost, cerrar temporalmente acceso web si es necesario,
confirmar identidad/volúmenes, instalar MU guard root-owned no escribible
por PHP en mu-plugins (fuera de binds de tema/core), verificar carga efectiva.
Conservar original y restaurar prelaunch estático si cualquier test falla.
No habilitar nuevo vhost sin guard cargado y no habilitar ambos vhosts.
Ensayar login HTTPS y admin autenticado; rechazar AJAX/import/checkout
anónimos, REST sin sesión o nonce, admin-post, uploads públicos, rutas
comerciales; confirmar que homepage visitante sigue siendo estática.
Comprobar que el guard y la configuración persisten tras arranque.
No exportar contraseñas, cookies, datos ni credenciales. El operador usa
su cuenta existente; si no la recuerda, acordar recuperación legítima.
No activar pagos, publicar productos, ejecutar tareas ni tocar TEST.

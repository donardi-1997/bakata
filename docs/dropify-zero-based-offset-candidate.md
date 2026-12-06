# Candidato de paginación normal de Dropify 4.7.3

Experimento explícito, no instalación ni permiso de captura. `startData` podría ser un offset convencional; no se ha confirmado el contrato remoto. La opción no modifica el build normal por defecto ni se combina con catalog-only.

```sh
python3 scripts/harden-dropify.py original.zip candidate.zip --zero-based-offset
python3 scripts/verify-dropify.py original.zip --zero-based-offset
```

Evidencia comunicada por el operador (2026-12-06 UTC), en el host de producción con archivos temporales y sin sustituir el plugin activo: ZIP original SHA-256 bf23c6b1c5dd640aab3d38e3f370a41fbd60139ac60a1ce5f0347a059e9b6700; candidato local SHA-256 021419676ead8bb0f8b78ebaa5eb305409a5cd1a0d8c15c33f1470619347cbbe. Un archivo PHP modificado respecto al build normal corregido; 35 lint, 8 rechazos, 12 aserciones de despacho con stubs, 16 HPOS/read-only con stubs, 7 casos aritméticos; recuperación y rollback de 53 archivos originales en temporal. Smoke sintético de instalación, activación y CRUD de borrador en WordPress 7.1.5 / WooCommerce 11.3.1 / PHP 8.3.37 con red interna: pasó, con aviso de país no configurado. No certifica importación, despacho, inicialización comercial colombiana, ni restauración integral. El digest corresponde al artefacto local comunicado, no a un build CI de este PR.

No consultar Dropi adicionalmente con la instalación original que desactiva TLS. Pendientes: autorización de captura y frecuencia, verificación del contrato remoto, revisión comercial y de seguridad, rollout aprobado y recolector de producción revisado. No habilitar ni eludir los gates del recolector de staging. El total literal 9999 no representa cobertura verificada.

## Reconciliación y uso para automatización (2026-12-06)

El lector aislado existente `scripts/dropify-capture-page.php` usa `getProducts(10,($page-1)*10, ... ,'id','asc', ...)`; `tools/dropify-quarantine/catalog-bridge.php` también calcula el offset por página. Este flag corrige la vista normal, no modifica el lector catalog-only. CI ejecuta explícitamente el verificador con `--zero-based-offset` junto a las dos variantes anteriores; no publica ni instala el candidato normal. La prueba de aritmética no acredita servidor remoto. Las copias documentales públicas de terceros citadas en el comentario del PR respaldan el offset base cero, pero falta comprobación autorizada del endpoint vigente. No habilitar automatización live por este cambio.

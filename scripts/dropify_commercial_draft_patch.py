"""Opt-in draft-only containment for the exact audited commercial candidate.

Not a production release. This deliberately disables some plugin features.
"""
from dropify_security_patch import one


def patch_commercial_draft(name, source):
    if name == "clasess/models/ProductsModel.php":
        source = one(source, """    ) {



        $success = false;""", """    ) {
        // Do not mutate an existing product or attach an existing variation.
        if ($productaction === 'SYNC' || !empty($productselect) || !empty($chose_variations)) {
            return ['success' => false, 'message' => 'Existing product sync disabled'];
        }

        $success = false;""")
        source = one(source, "                update_post_meta($post_id, '_dropi_product', serialize($product));",
                     "                // Do not persist opaque provider payloads in product metadata.")
        source = one(source, "                update_post_meta($post_id, '_dropi_token', $store[0]->token);",
                     "                // The provider credential is never copied to a product.")
        source = one(source, "                $this->setImportedOnImportLits($product, $post_id, $token);",
                     "                // Remote import-list mutation is disabled in this candidate.")
        start = source.index("    private function setPostImages($post_id, $gallery)")
        end = source.index("    /**\n     * Obtener Bodega", start)
        source = source[:start] + """    private function setPostImages($post_id, $gallery)
    {
        // Network image fetching is disabled until a bounded egress design is approved.
        return;
    }

""" + source[end:]
    replacements = {
        "wc-dropi-integration.php": "                    update_post_meta($product->post_id, '_dropi_token', $token);",
        "clasess/Helper.php": "                    update_post_meta($product->post_id,'_dropi_token', $token);",
        "clasess/models/OrdersModel.php": "                update_post_meta($product->post_id, '_dropi_token', $token);",
    }
    if name in replacements:
        source = one(source, replacements[name],
                     "                    // Legacy credential replication to products disabled.")
    return source

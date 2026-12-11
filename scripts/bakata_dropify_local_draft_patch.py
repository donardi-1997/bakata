"""Exact deployed Dropify 4.7.3 model adapter; no raw credentials in product metadata."""
import hashlib
from pathlib import Path

MODEL_SHA = "8c3a585909dd3d8ecffeecd0f85d66335839ac6736cc7342f8282619c70538c1"

def patch_model(data):
    if hashlib.sha256(data).hexdigest() != MODEL_SHA:
        raise ValueError("unexpected deployed Dropify model")
    text=data.decode()
    start=text.index("    public function import_product(")
    body=text.index("    ) {", start)+len("    ) {")
    end=text.index("    private function create_product_attributes(",body)
    return (text[:body]+"""
        require_once WPMU_PLUGIN_DIR . '/bakata-c1-catalog/DropifyDraftImport.php';
        return \\\\Bakata\\\\Core\\\\Commerce\\\\DropifyDraftImport::create(
            $this, $product, $store, $productaction, $variationstoimport, $productselect, $chose_variations
        );
    }


""".replace("\\\\","\\")+text[end:]).encode()

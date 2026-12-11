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
            $this, $product, $store, $productaction, $variationstoimport, $productselect, $chose_variations, $sob_images
        );
    }


""".replace("\\\\","\\")+text[end:]).encode()

def patch_ui(data):
    text=data.decode()
    old="JPIODFW_showAlert('Felicidades!', 'El producto ha sido sincronizado con dropi exitosamente', 'success', 'Ok');"
    if text.count(old)!=1:
        raise ValueError("unexpected Dropify success message")
    return text.replace(old,"JPIODFW_showAlert('Borrador creado', response.message, 'success', 'Ok');").encode()

def patch_bulk(data):
    text=data.decode()
    anchor="    public function process_bulk_action()\n    {"
    if text.count(anchor)!=1:
        raise ValueError("unexpected Dropify bulk entry")
    return text.replace(anchor,anchor+"""
        if (in_array($this->current_action(), ['import','bulk-import'], true)
            || ($_POST['action'] ?? '')==='bulk-import'
            || ($_POST['action2'] ?? '')==='bulk-import') {
            wp_die('Usa la importación individual desde Dropify para crear un borrador.', '', ['response'=>403]);
        }
""").encode()

def patch_installed_media(data):
    text=data.decode()
    old="$this, $product, $store, $productaction, $variationstoimport, $productselect, $chose_variations\n"
    if text.count(old)!=1 or "DropifyDraftImport::create(" not in text:
        raise ValueError("unexpected installed draft adapter")
    return text.replace(old,old.rstrip("\n")+", $sob_images\n").encode()

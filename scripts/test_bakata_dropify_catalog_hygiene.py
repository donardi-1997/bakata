"""Validate exact installed source transformations without network or WP bootstrap."""
import pathlib, sys, hashlib, re
from bakata_dropify_catalog_hygiene_patch import patch_table, patch_model
table,model=map(lambda p:pathlib.Path(p).read_bytes(),sys.argv[1:3])
t=patch_table(table).decode()
m=patch_model(model).decode()
start=m.index("    public function getProducts(")
end=m.index("    /** get product by sku from woocomerce */",start)
block=m[start:end]
assert "$startData = (($current_page - 1) * $per_page);" in t
assert "$startData = ($current_page * $per_page);" not in t
assert "wc_print_r($products, true)" not in t
assert "wc_print_r($item->shops, true)" not in t
assert "var_dump($e)" not in t
assert "logger->" not in block
assert "assignStoreName($decoded->objects, $publicStore)" in block
assert "['id' => $token->id, 'store' => $token->store]" in block
assert "wp_remote_retrieve_response_code" in block
assert block.count("wp_remote_post(")==1
assert "DropifyDraftImport::create(" in m
original=model.decode()
assert m[end:]==original[original.index("    /** get product by sku from woocomerce */",original.index("    public function getProducts(")):]
for f,data in ((patch_table,table),(patch_model,model)):
    try: f(data+b"\n")
    except ValueError: pass
    else: raise AssertionError("wrong source accepted")
print("CATALOG_HYGIENE_CHECKS_PASS")

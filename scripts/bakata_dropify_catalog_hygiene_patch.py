"""Exact installed 4.7.3 catalog hygiene patch; no provider calls."""
import hashlib

TABLE_SHA = "ac647483438efd00550bc738a3efe81830929fcad4c735b584dfae53dc7eb8ee"
MODEL_SHA = "88ae8ae2fb21682066facdf32b53571d879ee3edb20a221460a7458da5b46712"


def one(text, old, new):
    if text.count(old) != 1:
        raise ValueError("catalog patch anchor mismatch")
    return text.replace(old, new)


def patch_table(data):
    if hashlib.sha256(data).hexdigest() != TABLE_SHA:
        raise ValueError("unexpected installed catalog table")
    text = data.decode()
    text = one(text, "$startData = ($current_page * $per_page);",
               "$startData = (($current_page - 1) * $per_page);")
    text = one(text, "$logger->info(wc_print_r($products, true), array('source' => 'dropi-products'));",
               "$logger->info('Catalog page returned', array('source' => 'dropi-products'));")
    text = one(text, "$logger->info(wc_print_r('Exception: ' . $e, true), array('source' => 'dropi-products'));",
               "$logger->info('Catalog page failed', array('source' => 'dropi-products'));")
    text = one(text, "$this->logger->info(wc_print_r($item->shops, true), array('source' => 'dropi-products'));",
               "// Do not log provider shop objects.")
    text = one(text, "            var_dump($e);", "            // Do not expose provider exceptions.")
    return text.encode()


def patch_model(data):
    if hashlib.sha256(data).hexdigest() != MODEL_SHA:
        raise ValueError("unexpected installed catalog model")
    text = data.decode()
    start = text.index("    public function getProducts(")
    end = text.index("    /** get product by sku from woocomerce */", start)
    method = text[start:end]
    # Scope to listing, not detail, import, credentials or order functions.
    anchor = "        $response = wp_remote_post("
    pos = method.index(anchor)
    if method.count(anchor) != 1:
        raise ValueError("unexpected catalog transport")
    prefix = method[:pos]
    guard = """        // Keep the credential in the existing connector only.
        if (!is_object($token) || !isset($token->id, $token->store, $token->token)
            || !is_string($token->store) || $token->store === '') {
            return 'Integración de catálogo no disponible.';
        }

"""
    prefix = one(prefix, "        $args = array(\n", guard + "        $args = array(\n")
    suffix = """        $response = wp_remote_post($endpoint, $args);
        if (is_wp_error($response)) {
            return 'No se pudo consultar el catálogo.';
        }
        $status = (int) wp_remote_retrieve_response_code($response);
        if ($status !== 200) {
            return 'Consulta de catálogo rechazada (HTTP ' . $status . ').';
        }
        $decoded = json_decode(wp_remote_retrieve_body($response));
        if (!is_object($decoded) || ($decoded->isSuccess ?? null) !== true
            || !is_array($decoded->objects ?? null) || count($decoded->objects) > (int)$per_page) {
            return 'Respuesta de catálogo no válida.';
        }
        foreach ($decoded->objects as $item) {
            if (!is_object($item)) { return 'Respuesta de catálogo no válida.'; }
        }
        // The listing needs only store identity. Do not attach the token row.
        $publicStore = (object) ['id' => $token->id, 'store' => $token->store];
        $objects = $this->TokenModel->assignStoreName($decoded->objects, $publicStore);
        return ['isSuccess' => true, 'count' => $decoded->count ?? null, 'objects' => $objects];
    }

"""
    return (text[:start] + prefix + suffix + text[end:]).encode()

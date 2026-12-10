"""Context-checked source patch for Dropify's category and description filters.

Applied to the exact upstream 4.7.3 ZIP by the existing Dropify builder. It
fails closed when the vendor changes the surrounding source, so a plugin update
cannot silently lose the fix.

The patch fixes the selected-value typo (``category_filters`` vs
``category_filter``) and exposes the outgoing product query through the
``wc_dropi_products_request_data`` filter, so Bakatá Core can adjust the
provider payload without editing the vendor plugin again. The exact provider
field for a category filter is still unconfirmed by Dropi's API contract.
"""
from dropify_security_patch import one


def patch_category_filter(name, source):
    if name == "clasess/tables/Product_List.php":
        source = one(
            source,
            "$category_filter = isset($_GET['category_filters']) ?  $_GET['category_filters'] : '';",
            "$category_filter = isset($_GET['category_filter']) ? $_GET['category_filter'] : '';",
        )
    if name == "clasess/models/ProductsModel.php":
        if "wc_dropi_products_request_data" in source:
            return source
        source = one(
            source,
            """        if ($category_filter != null) {
            $data['category'] = $category_filter;
        }""",
            """        if ($category_filter != null) {
            $data['category'] = array((string) $category_filter);
        }
        if (function_exists('apply_filters')) {
            $data = apply_filters('wc_dropi_products_request_data', $data, array(
                'category' => $category_filter,
                'have_stock' => $filter_have_stock,
                'have_description' => $filter_have_description,
            ));
        }""",
        )
    return source

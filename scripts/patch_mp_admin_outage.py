#!/usr/bin/env python3
"""Build a quarantined MP 8.11.0 candidate; never install or contact providers."""
import argparse
import hashlib
from pathlib import Path
import zipfile

UPSTREAM_SHA = "07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989"
ROOT = "woocommerce-mercadopago/"


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError("upstream patch context mismatch")
    return source.replace(old, new)


def patch(name, source):
    if name == "src/Configs/Seller.php":
        source = replace_once(source, "        return $response->getStatus() === 401;",
            """        $status = $response->getStatus();
        if ($status !== 200 && $status !== 401) {
            // Unknown is neither valid nor expired. Do not cache a success.
            throw new \\MercadoPago\\Woocommerce\\Api\\Http\\TransportException(
                'credential_status_unavailable',
                'Credential verification temporarily unavailable.'
            );
        }
        return $status === 401;""")
    elif name == "src/Gateways/AbstractGateway.php":
        source = replace_once(source,
            "        if ($this->mercadopago->sellerConfig->isExpiredPublicKey($publicKeyProd)) {",
            """        try {
            $expired = $this->mercadopago->sellerConfig->isExpiredPublicKey($publicKeyProd);
        } catch (TransportException $failure) {
            // Administrative diagnostic only: no credential, payment or HTTP mutation.
            // Return before the one-hour valid/expired transient can be written.
            return [
                'type' => 'title',
                'title' => __('Credential verification temporarily unavailable. No credential status was confirmed. Do not enable payments until verification succeeds.', 'woocommerce-mercadopago'),
                'value' => '',
            ];
        }
        if ($expired) {""")
    elif name == "src/Endpoints/IntegrationWebhook.php":
        source = replace_once(source,
            "            $isExpiredPublicKey = $this->sellerConfig->isExpiredPublicKey($publicKeyProd);",
            """            try {
                $isExpiredPublicKey = $this->sellerConfig->isExpiredPublicKey($publicKeyProd);
            } catch (\\MercadoPago\\Woocommerce\\Api\\Http\\TransportException $failure) {
                // Never report link_updated after an unknown credential status.
                return 'admin.php?page=mercadopago-settings';
            }""")
    return source


PATCHED = ("src/Configs/Seller.php", "src/Gateways/AbstractGateway.php",
           "src/Endpoints/IntegrationWebhook.php")


def build(source, output):
    raw = Path(source).read_bytes()
    if hashlib.sha256(raw).hexdigest() != UPSTREAM_SHA:
        raise ValueError("exact upstream MP 8.11.0 ZIP required")
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(output, "x", zipfile.ZIP_DEFLATED) as candidate:
        seen = set()
        for entry in original.infolist():
            name = entry.filename
            if (name in seen or not name.startswith(ROOT) or "\\" in name
                    or ".." in name.split("/") or entry.file_size > 32 * 1024 * 1024):
                raise ValueError("unsafe upstream ZIP entry")
            seen.add(name)
            data = original.read(entry)
            relative = name[len(ROOT):]
            if relative in PATCHED:
                data = patch(relative, data.decode("utf-8")).encode("utf-8")
            info = zipfile.ZipInfo(name, (2026, 12, 9, 0, 0, 0))
            info.create_system = 3
            info.external_attr = entry.external_attr
            info.compress_type = zipfile.ZIP_DEFLATED
            candidate.writestr(info, data)
        if not all(ROOT + name in seen for name in PATCHED):
            raise ValueError("missing patch targets")
    return hashlib.sha256(Path(output).read_bytes()).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("upstream", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print("quarantined_candidate_sha256=" + build(args.upstream, args.output))

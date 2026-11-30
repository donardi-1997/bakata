# MKT-01 — Offline marketing attribution manifest

Run from services/intelligence:

    python -m intelligence.marketing_attribution < /private/manifest.json

Python API: intelligence.marketing_attribution.report(data) returns a deterministic validated manifest, SHA-256 of the ASCII canonical JSON (sorted keys, compact separators), generated links and explicit false authority flags. It never accesses the network or writes data.

Synthetic input:

    {
      "version": "marketing-attribution-v1",
      "product_ref": "dropify.7.12",
      "experiment_ref": "exp-1",
      "review_ref": "review-1",
      "platform": "meta",
      "attribution": {"model": "last-paid-click", "window_days": 7},
      "start_utc": "2026-12-01T00:00:00Z",
      "end_utc": "2026-12-08T00:00:00Z",
      "destination": "https://bakata.store/product/test-product/",
      "campaigns": [
        {"campaign_ref": "c-1", "variants": ["v-1", "v-2"]},
        {"campaign_ref": "c-2", "variants": ["v-1"]}
      ]
    }

The first link is:
https://bakata.store/product/test-product/?utm_source=meta&utm_medium=paid_social&utm_campaign=exp-1~c-1&utm_content=v-1

Exactly one platform per manifest: meta and tiktok map to paid_social; google maps to paid_search (not display or video). The internal proposed last-paid-click model requires an explicit 1–30 day window; does not assert that platforms implement this model. Exact UTC seconds; half-open experiment window of at most 90 days. Maximum 20 campaigns and 10 variants per campaign, 64 KiB input; references reuse the IC/ICO ASCII reference validator. Campaign references must be unique within the manifest; variant references must be unique within their campaign. The tilde separator is forbidden in individual references, so the experiment/campaign composition is unambiguous. List order is significant in the manifest digest. A repeated manifest is deterministic, not a globally unique persistent registration.

Destination is restricted to HTTPS exact bakata.store and a single lowercase ASCII slug (1–128 characters) under /product/ or /producto/, with optional trailing slash. Existing query strings, fragments, encoded path segments, alternative hosts, ports, userinfo and arbitrary paths are rejected. This is intentionally stricter than a general URL parser; no HTTP verification of product existence, redirects, WooCommerce permalink setup or product mapping is performed. Review destination mapping and permalink before real use. Use only opaque non-personal references; syntactic validation cannot certify that a reference or slug does not encode private information. No click IDs, tracking pixels, cookies or customer identifiers are collected.

Invalid JSON, duplicate keys, malformed dates, unexpected fields and invalid references produce no partial output; CLI returns code 2 with a generic diagnostic. Direct Python caller must pass a dict, not raw JSON. The digest is an integrity reference, not a signature or authenticated approval. No persistent registry, cross-manifest uniqueness, ledger binding, real attribution, consent, traffic collection, publication or authorization. No WooCommerce or advertising side effects. Those remain subsequent stages. Do not distribute generated links before review.

Verification: in the isolated Python copy of the existing reference module and the new files, six unittest methods passed; before implementation the test import failed as expected because the new module did not exist. The repository's full Foundation checks discover the new test automatically; cumulative CI still required. No clone was available in the local sandbox due to DNS/network restrictions. Local test/source Git blob hashes match the uploaded files. Run:

    python -m unittest discover -s tests -p test_marketing_attribution.py -v

Next: MKT-02, offline ad metrics bound to manifest digest and campaign/variant, with exact COP arithmetic and explicit coverage. Real channel policy and platform choice still require approval.

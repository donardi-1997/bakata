#!/usr/bin/env python3
"""Read-only integrity gate for the previously reviewed plugin ZIP; never installs it."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import stat
import zipfile

PIN = "07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989"
VERSION = "8.11.0"
ROOT = "woocommerce-mercadopago"
MAIN = ROOT + "/woocommerce-mercadopago.php"
WEBHOOK_HANDLER = ROOT + "/src/Notification/WebhookNotification.php"
ABSTRACT_NOTIFICATION = ROOT + "/src/Notification/AbstractNotification.php"
MAX_ARCHIVE = 20 * 1024 * 1024
MAX_EXPANDED = 40 * 1024 * 1024
MAX_ENTRIES = 3000

def require(ok, label):
    if not ok:
        raise ValueError(label)

def verify(path, *, expected=PIN):
    # expected is injectable only for offline tests; the CLI always uses the fixed pin.
    require(path.is_file() and not path.is_symlink(), "regular ZIP required")
    require(0 < path.stat().st_size <= MAX_ARCHIVE, "ZIP size outside limits")
    with path.open("rb") as stream:
        hasher = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
        digest = hasher.hexdigest()
        require(digest == expected, "ZIP SHA256 differs from reviewed pin")
        stream.seek(0)
        with zipfile.ZipFile(stream) as archive:
            rows = archive.infolist()
            require(0 < len(rows) <= MAX_ENTRIES, "ZIP entry count outside limits")
            expanded = sum(row.file_size for row in rows)
            require(0 < expanded <= MAX_EXPANDED, "ZIP expanded size outside limits")
            seen = {}
            for row in rows:
                name = row.filename
                parts = name.rstrip("/").split("/")
                require(parts[0] == ROOT and all(x not in {"", ".", ".."} for x in parts)
                        and "\\" not in name and ":" not in name
                        and row.orig_filename == name and not any(ord(c)<32 for c in name),
                        "unsafe member path")
                require(all(not x.endswith((" ", ".")) for x in parts), "ambiguous member path")
                canonical = "/".join(parts).casefold()
                require(canonical not in seen, "duplicate member path")
                mode = stat.S_IFMT(row.external_attr >> 16)
                require(mode in (0, stat.S_IFDIR if row.is_dir() else stat.S_IFREG), "nonregular member")
                require(not row.flag_bits & 1, "encrypted member")
                require(len(parts)>1 or row.is_dir(), "root is not directory")
                seen[canonical] = row.is_dir()
            for name in seen:
                parts = name.split("/")
                require(all(seen.get("/".join(parts[:i]), True) for i in range(1,len(parts))), "file used as directory")
            require(MAIN.casefold() in seen and not seen[MAIN.casefold()], "plugin main file missing")
            require(archive.getinfo(MAIN).file_size <= 64 * 1024, "plugin main file exceeds limit")
            require(WEBHOOK_HANDLER.casefold() in seen and not seen[WEBHOOK_HANDLER.casefold()],
                    "native WebhookNotification source missing")
            require(ABSTRACT_NOTIFICATION.casefold() in seen and not seen[ABSTRACT_NOTIFICATION.casefold()],
                    "native AbstractNotification source missing")
            require(archive.testzip() is None, "ZIP CRC mismatch")
            header = archive.read(MAIN)[:8192].decode("utf-8", errors="replace")
            versions = re.findall(r"^\s*\*?\s*Version:\s*([^\s]+)\s*$",header,re.M)
            authors = re.findall(r"^\s*\*?\s*Author:\s*(.*?)\s*$",header,re.M)
            wc_versions = re.findall(r"^\s*\*?\s*WC tested up to:\s*([^\s]+)\s*$",header,re.M)
            require(versions == [VERSION] and authors == ["Mercado Pago"], "unexpected plugin identity")
            require(wc_versions == ["11.0.1"], "unexpected tested WooCommerce version")
            webhook_source = archive.read(WEBHOOK_HANDLER)
            abstract_source = archive.read(ABSTRACT_NOTIFICATION)
            require(
                re.search(rb"class\s+WebhookNotification\s+extends\s+AbstractNotification", webhook_source) is not None
                and re.search(
                    rb"public\s+function\s+handleSuccessfulRequestInternal\s*\(\s*\$data\s*,\s*\$order\s*\)\s*:\s*void",
                    webhook_source,
                ) is not None,
                "native WebhookNotification reconciliation API changed",
            )
            require(
                re.search(
                    rb"public\s+function\s+setResponse\s*\(\s*int\s+\$status\s*,\s*string\s+\$message\s*\)\s*:\s*void",
                    abstract_source,
                ) is not None,
                "native notification response interception API changed",
            )
    return {"schema":"bqi-mp-artifact-v1","version":VERSION,"sha256":digest,
            "entries":len(rows),"expanded_bytes":expanded,"wc_tested_up_to":wc_versions[0],
            "qa_wc_version":"11.3.1","native_reconciliation_contract":"VERIFIED",
            "result":"INTEGRITY_ONLY","installation_authorized":False}

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("zip", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.zip),sort_keys=True))
    except (OSError, ValueError, KeyError, RuntimeError, zipfile.BadZipFile):
        parser.exit(1,"Package rejected; no installation performed.\n")

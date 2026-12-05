#!/usr/bin/env python3
"""Verify the pinned official Mercado Pago for WooCommerce 8.11.0 archive."""
import hashlib
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import zipfile

EXPECTED_SHA256 = "07e8eadb8de4cea555b471a7e821fbec4eb49bd48ec90a9695dbe761d00e3989"
PLUGIN_ROOT = "woocommerce-mercadopago"
PLUGIN_FILE = f"{PLUGIN_ROOT}/{PLUGIN_ROOT}.php"
MAX_ENTRIES = 50_000
MAX_UNCOMPRESSED_BYTES = 500 * 1024 * 1024


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def verify(archive, expected=EXPECTED_SHA256):
    if sha256_file(archive) != expected:
        raise ValueError("archive hash mismatch")

    with zipfile.ZipFile(archive) as package:
        rows = package.infolist()
        if (len(rows) > MAX_ENTRIES
                or sum(row.file_size for row in rows) > MAX_UNCOMPRESSED_BYTES):
            raise ValueError("archive exceeds limits")

        seen = set()
        main_file_found = False
        for row in rows:
            name = row.filename
            path = PurePosixPath(name)
            raw_parts = name.rstrip("/").split("/")
            mode = row.external_attr >> 16
            file_type = stat.S_IFMT(mode)
            if (not path.parts or path.is_absolute()
                    or not raw_parts or raw_parts[0] != PLUGIN_ROOT
                    or any(part in ("", ".", "..") for part in raw_parts)
                    or "\\" in name or "\x00" in name
                    or name in seen or stat.S_ISLNK(mode)
                    or file_type not in (0, stat.S_IFREG, stat.S_IFDIR)
                    or (row.is_dir() and file_type == stat.S_IFREG)
                    or (not row.is_dir() and file_type == stat.S_IFDIR)):
                raise ValueError("unsafe archive member")
            seen.add(name)
            if name.rstrip("/") == PLUGIN_FILE:
                if row.is_dir() or row.file_size > 64 * 1024:
                    raise ValueError("invalid plugin entry point")
                main_file_found = True

        if not main_file_found:
            raise ValueError("plugin entry point missing")

        try:
            with package.open(PLUGIN_FILE) as stream:
                header = stream.read(8192).decode("utf-8", errors="replace")
        except (KeyError, OSError, RuntimeError) as exc:
            raise ValueError("plugin entry point unreadable") from exc
        if not re.search(r"^\s*\*?\s*Version:\s*8\.11\.0\s*$", header, re.M):
            raise ValueError("plugin version mismatch")
    return len(rows)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: verifier MERCADOPAGO_ZIP")
    try:
        entries = verify(Path(sys.argv[1]))
        print(f"Verified Mercado Pago for WooCommerce 8.11.0: {entries} archive entries")
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        sys.exit("Artifact rejected: " + str(exc))

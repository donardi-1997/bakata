"""Publish a minimized weekly market projection for the read-only WordPress panel.

The projection contains only aggregates, status codes and at most five public
listings per candidate. It is written atomically (0640, private directory,
exclusive lock, no symlink/hardlink) and never rolls back to an older run.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import secrets
import stat

from .market_report import STATUS, risks, status_code

NAME = "market.json"
MAX_BYTES = 262144
MAX_LISTINGS = 5


def _dec(value) -> str | None:
    return None if value is None else f"{value:.2f}"


def project(report: dict) -> dict:
    candidates = []
    ranked = sorted(report["candidates"], key=lambda c: (STATUS[status_code(c)][0], -c["matched"], c["id"]))
    for c in ranked[:60]:
        econ = c["economics"]
        median = (econ["scenarios"] or {}).get("median")
        dropi = c.get("dropi") or {}
        listings = sorted(c["listings"], key=lambda l: (l["price_minor"] is None, l["price_minor"] or 0))
        candidates.append({
            "id": c["id"], "name": c["name"][:300], "status": status_code(c), "competition": c["competition"],
            "matched": c["matched"], "confirmed": c["confirmed"], "sources_with_match": c["sources_with_match"],
            "market": None if not econ["market"] else {k: econ["market"][k] for k in ("n", "min", "median", "max")},
            "min_viable_price_minor": econ["min_viable_price_minor"],
            "margin_pct": _dec(median["margin_pct"]) if median else None,
            "max_cpa_minor": median["max_cpa_minor"] if median else None,
            "breakeven_roas": _dec(median["breakeven_roas"]) if median and median["breakeven_roas"] else None,
            "missing_inputs": list(econ["missing_inputs"]), "risks": risks(c)[:6],
            "dropi_status": (c.get("dropi") or {}).get("status", "not_loaded"),
            "dropi_base_price_minor": (c.get("dropi") or {}).get("base_price_minor")
            if (c.get("dropi") or {}).get("status") == "fresh" else None,
            "dropi_stock": (c.get("dropi") or {}).get("simple_stock")
            if (c.get("dropi") or {}).get("status") == "fresh" else None,
            "dropi_capture_at": c.get("supplier_captured_at") or dropi.get("captured_at"),
            "dropi_capture_sha256": c.get("supplier_page_sha256"),
            "dropi_approval_ref": c.get("supplier_approval_ref"),
            "dropi_sku": c.get("supplier_sku") or dropi.get("sku") or None,
            "dropi_type": c.get("supplier_type"),
            "dropi_stock_reported": c.get("supplier_stock_reported")
            if "supplier_stock_reported" in c else dropi.get("simple_stock"),
            "market_to_base_ratio": c.get("market_to_base_ratio"),
            "listings": [{"source": l["source"], "state": l["state"], "price_minor": l["price_minor"],
                          "available": l["available"], "seller": (l["seller"] or None) and l["seller"][:120],
                          "title": l["title"][:300], "url": l["url"],
                          "price_change_pct": None if l["price_change_pct"] is None else f"{l['price_change_pct']:.1f}"}
                         for l in listings[:MAX_LISTINGS]],
        })
    return {"schema": "bakata-market-report-v1", "run_id": report["run_id"], "generated_at": report["generated_at"],
            "sources": report["sources"], "blocked": [{"source": b["source"], "reason": b["reason"][:300]}
                                                      for b in report["blocked_sources"]][:40],
            "candidates": candidates, "approval_granted": False}


def encode(projection: dict) -> bytes:
    raw = json.dumps(projection, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_BYTES:
        raise ValueError("Market projection exceeds size budget")
    return raw


def _regular(fd: int) -> os.stat_result:
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.geteuid() or info.st_mode & 0o027):
        raise ValueError("Unsafe market projection file")
    return info


def publish(projection: dict, directory: Path) -> dict:
    directory = Path(directory)
    if not directory.is_absolute():
        raise ValueError("Absolute publication directory required")
    raw = encode(projection)
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    lock = temporary = None
    try:
        info = os.fstat(dfd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o027:
            raise ValueError("Unsafe market publication directory")
        lock = os.open(".publish.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                       0o600, dir_fd=dfd)
        _regular(lock)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            previous_fd = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dfd)
        except FileNotFoundError:
            previous_fd = None
        if previous_fd is not None:
            with os.fdopen(previous_fd, "rb") as handle:
                if not 0 < _regular(handle.fileno()).st_size <= MAX_BYTES:
                    raise ValueError("Invalid previous market projection size")
                previous = json.loads(handle.read(MAX_BYTES + 1))
            if (previous["run_id"] > projection["run_id"]
                    or datetime.fromisoformat(previous["generated_at"]) > datetime.fromisoformat(projection["generated_at"])):
                raise ValueError("Market publication would roll back to an older run")
            if previous == projection:
                return {"status": "unchanged", "run_id": projection["run_id"]}
        temporary = ".market-" + secrets.token_hex(16)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
        with os.fdopen(fd, "wb") as target:
            target.write(raw)
            target.flush()
            os.fchmod(target.fileno(), 0o640)
            os.fsync(target.fileno())
        os.replace(temporary, NAME, src_dir_fd=dfd, dst_dir_fd=dfd)
        temporary = None
        os.fsync(dfd)
        return {"status": "published", "run_id": projection["run_id"]}
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary, dir_fd=dfd)
            except FileNotFoundError:
                pass
        if lock is not None:
            os.close(lock)
        os.close(dfd)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--directory", required=True, type=Path)
    args = parser.parse_args(argv)
    os.umask(0o077)
    result = publish(project(json.loads(args.report.read_text(encoding="utf-8"))), args.directory.resolve(strict=True))
    print(json.dumps(result))


if __name__ == "__main__":
    main()

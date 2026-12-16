"""Pure gate for starting the commercial learning stage (ABC/XYZ).

The methodology (INTELLIGENCE-PRODUCT-SELECTION-METHODOLOGY.md, sections
2.4 and 11) defers ABC/XYZ until at least 12 monthly buckets of matured COD
sales exist, with pre-registered conventions. This module only answers
whether that precondition holds from declared inputs; it does not ingest
sales, assign classes, score products or start bandits.

Maturity of a month is a claim of the caller (sales settlement and returns
window closed). This gate cannot verify it and never treats missing months
as zero sales.
"""
import re

MIN_MATURED_MONTHS = 12
_MONTH = re.compile(r"(\d{4})-(0[1-9]|1[0-2])")


def assess(months, *, conventions_ref=None):
    """Return the readiness of the learning stage from matured month keys.

    ``months`` is an iterable of 'YYYY-MM' keys already considered matured.
    ``conventions_ref`` is the opaque reference of the pre-registered
    ABC/XYZ conventions (thresholds, variability measure, reorder policy);
    without it the gate stays closed. Readiness only means "may register the
    conventions and evaluate", never "may run bandits".
    """
    if isinstance(months, (str, bytes)) or months is None:
        raise ValueError("Matured months must be an iterable of YYYY-MM keys")
    seen = set()
    ordered = []
    try:
        iterator = iter(months)
    except TypeError:
        raise ValueError("Matured months must be iterable") from None
    for month in iterator:
        if not isinstance(month, str) or _MONTH.fullmatch(month) is None:
            raise ValueError("Invalid matured month key")
        if month in seen:
            continue
        seen.add(month)
        ordered.append(month)
    ordered.sort()
    if conventions_ref is not None:
        if not isinstance(conventions_ref, str) or re.fullmatch(
                r"[A-Za-z0-9._:-]{1,128}", conventions_ref) is None:
            raise ValueError("Invalid conventions reference")
    blockers = []
    if len(ordered) < MIN_MATURED_MONTHS:
        blockers.append("insufficient-matured-months")
    if conventions_ref is None:
        blockers.append("conventions-not-registered")
    return {
        "ready": blockers == [],
        "matured_months": len(ordered),
        "required_months": MIN_MATURED_MONTHS,
        "first_month": ordered[0] if ordered else None,
        "last_month": ordered[-1] if ordered else None,
        "conventions_ref": conventions_ref,
        "blockers": blockers,
        # Even ready, adaptive allocation stays deferred by the methodology.
        "bandits_allowed": False,
    }

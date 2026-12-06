"""Conservative pre-screening of raw market listings: confirmed, probable or rejected.

Complements ``matching`` (reviewed, attribute-normalized proposals and
``approve_pair``): this module only triages raw search results so that
'probable' pairs can be sent to that existing human review flow.

* confirmed: identical valid GTIN (or an explicit human decision recorded elsewhere).
* probable: high textual similarity, no brand or measured-variant conflict. Needs review.
* rejected: different GTIN, conflicting brand, added/omitted/conflicting measured
  attribute (e.g. 500 ml vs 1 L), or insufficient similarity. Similar is not equivalent.
"""
from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import re
import unicodedata

CONFIRMED, PROBABLE, REJECTED = "confirmed", "probable", "rejected"
PROBABLE_THRESHOLD = 0.72
STOPWORDS = frozenset("""a al con de del el en la las los para por un una unos unas y o x e su sus tu
tus mas más sin tipo nuevo nueva original premium producto oferta envio envío gratis""".split())
UNITS = {
    "ml": ("volume", 1), "l": ("volume", 1000), "lt": ("volume", 1000), "lts": ("volume", 1000),
    "litro": ("volume", 1000), "litros": ("volume", 1000), "oz": ("fl_oz", 1),
    "mm": ("length", 0.1), "cm": ("length", 1), "m": ("length", 100), "pulgadas": ("inch", 1), "pulg": ("inch", 1),
    "g": ("mass", 1), "gr": ("mass", 1), "kg": ("mass", 1000),
    "w": ("power", 1), "mah": ("battery", 1), "gb": ("storage", 1), "tb": ("storage", 1024),
    "pieza": ("count", 1), "piezas": ("count", 1), "piece": ("count", 1), "pieces": ("count", 1),
    "unit": ("count", 1), "units": ("count", 1),
    "pack": ("count", 1), "packs": ("count", 1), "set": ("count", 1), "sets": ("count", 1),
    "paquete": ("count", 1), "paquetes": ("count", 1), "juego": ("count", 1), "juegos": ("count", 1),
    "pcs": ("count", 1), "unidad": ("count", 1), "unidades": ("count", 1),
    "und": ("count", 1), "ud": ("count", 1), "uds": ("count", 1),
}
MEASURE_UNIT_ALTERNATION = "|".join(
    sorted((re.escape(unit) for unit in UNITS), key=len, reverse=True)
)
MEASURE_UNIT_PATTERN = "(?:" + MEASURE_UNIT_ALTERNATION + ")"
MEASURE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(" + MEASURE_UNIT_ALTERNATION + r")\b")
MULTIPLIER_UNITS = tuple(
    unit for unit, (dimension, _) in UNITS.items()
    if dimension in {"volume", "fl_oz", "mass", "power", "battery", "storage"}
)
MULTIPLIER_UNIT_ALTERNATION = "|".join(
    sorted((re.escape(unit) for unit in MULTIPLIER_UNITS), key=len, reverse=True)
)
MEASURED_MULTIPLIER = re.compile(
    r"\b(\d+(?:[.,]\d+)?)\s*x\s*\d+(?:[.,]\d+)?\s*("
    + MULTIPLIER_UNIT_ALTERNATION + r")\b"
)
MEASURED_MULTIPLIER_SUFFIX = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:" + MULTIPLIER_UNIT_ALTERNATION
    + r")\s*x\s*(\d+(?:[.,]\d+)?)(?![\d.,])"
    + r"(?!\s*" + MEASURE_UNIT_PATTERN + r"\b)\b"
)
PACK_BEFORE_COUNT = re.compile(
    r"\b(?:packs?|sets?|paquetes?|juegos?|kits?|combos?|bundles?|lotes?)"
    r"\s*(?:(?:de|of|x)\s*)?(\d+(?:[.,]\d+)?)"
    r"(?![\d.,])(?!\s*" + MEASURE_UNIT_PATTERN + r"\b)\b"
)
PACK_AFTER_COUNT = re.compile(
    r"\b(\d+(?:[.,]\d+)?)\s*[- ]?(?:pack|packs|set|sets|paquete|paquetes|juego|juegos|kit|kits|combo|combos|bundle|bundles|lote|lotes)\b"
)
PACKAGE_MARKER = re.compile(
    r"\b(?:pack|packs|set|sets|paquete|paquetes|juego|juegos|kit|kits|combo|combos|bundle|bundles|lote|lotes)\b"
)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return " ".join(re.sub(r"[^a-z0-9.,]+", " ", text).split())


def tokens(text: str) -> list[str]:
    # Measurements are compared separately by ``measures``; drop them from text similarity.
    normalized = normalize(text)
    normalized = MEASURED_MULTIPLIER.sub(" ", normalized)
    normalized = MEASURED_MULTIPLIER_SUFFIX.sub(" ", normalized)
    words = [w.strip(".,") for w in MEASURE.sub(" ", normalized).split()]
    return [w for w in words if w and w not in STOPWORDS and (len(w) > 1 or w.isdigit())]


def _count_value(raw: str) -> int | None:
    """Parse integral counts, including either common thousands-group separator."""
    if raw.isdigit():
        return int(raw)
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw):
        return int(raw.replace(".", "").replace(",", ""))
    return None


def _add_count(found: dict[str, set[float | int]], raw: str) -> None:
    value = _count_value(raw)
    if value is None:
        found.setdefault("invalid_count", set()).add(1.0)
    else:
        found.setdefault("count", set()).add(value)


def measures(text: str) -> dict[str, set[float | int]]:
    normalized = normalize(text)
    found: dict[str, set[float | int]] = {}
    for raw, unit in MEASURE.findall(normalized):
        dimension, factor = UNITS[unit]
        if dimension == "count":
            _add_count(found, raw)
        else:
            found.setdefault(dimension, set()).add(round(float(raw.replace(",", ".")) * factor, 3))
    # A leading multiplier denotes multiple capacity-bearing units ("2x500ml"),
    # not the same variant as one 500 ml unit. Do not treat length dimensions like
    # "30x40 cm" as product counts.
    for raw, unit in MEASURED_MULTIPLIER.findall(normalized):
        if UNITS[unit][0] in {"volume", "fl_oz", "mass", "power", "battery", "storage"}:
            _add_count(found, raw)
    for (raw,) in MEASURED_MULTIPLIER_SUFFIX.findall(normalized):
        _add_count(found, raw)
    # Keep package identity separate from measured count, including marker-only
    # titles; catch counts in "2-pack", "pack x 2", "set de 2", and "2 unidades".
    if PACKAGE_MARKER.search(normalized):
        found.setdefault("package", set()).add(1.0)
    for pattern in (PACK_BEFORE_COUNT, PACK_AFTER_COUNT):
        for (raw,) in pattern.findall(normalized):
            _add_count(found, raw)
    return found


def _same_measure(dimension: str, left: float, right: float) -> bool:
    if dimension in {"count", "package"}:
        return left == right
    return abs(left - right) <= 0.1 * max(left, right)


def same_measure_dimensions(candidate: str, listing: str) -> bool:
    """Require the same measured variant, rejecting added or omitted dimensions/values."""
    wanted, offered = measures(candidate), measures(listing)
    if "invalid_count" in wanted or "invalid_count" in offered:
        return False
    if wanted.keys() != offered.keys():
        return False
    for dimension, values in wanted.items():
        left, right = sorted(values), sorted(offered[dimension])
        if len(left) != len(right) or any(not _same_measure(dimension, a, b) for a, b in zip(left, right)):
            return False
    return True


@dataclass(frozen=True)
class Match:
    state: str
    score: float
    reasons: tuple[str, ...]


def match(candidate_name: str, listing_title: str, *, candidate_gtin: str | None = None,
          listing_gtin: str | None = None, candidate_brand: str | None = None,
          listing_brand: str | None = None) -> Match:
    if candidate_gtin and listing_gtin:
        if candidate_gtin == listing_gtin:
            return Match(CONFIRMED, 1.0, ("gtin_equal",))
        return Match(REJECTED, 0.0, ("gtin_different",))
    reasons = []
    if candidate_brand and listing_brand:
        cb, lb = normalize(candidate_brand), normalize(listing_brand)
        generic = {"generico", "generica", "generic", "sin marca", "otro", "otros"}
        if cb not in generic and lb not in generic and cb != lb:
            return Match(REJECTED, 0.0, ("brand_conflict",))
        if cb == lb:
            reasons.append("brand_equal")
    candidate_measures, listing_measures = measures(candidate_name), measures(listing_title)
    if "invalid_count" in candidate_measures or "invalid_count" in listing_measures:
        return Match(REJECTED, 0.0, ("invalid_count",))
    if candidate_measures.keys() != listing_measures.keys():
        reason = "unobserved_attribute" if listing_measures.keys() - candidate_measures.keys() else "unobserved_candidate_attribute"
        return Match(REJECTED, 0.0, (reason,))
    for dimension, known_values in candidate_measures.items():
        known_values, offered_values = sorted(known_values), sorted(listing_measures[dimension])
        if len(offered_values) != len(known_values) or any(
            not _same_measure(dimension, known, offered)
            for known, offered in zip(known_values, offered_values)
        ):
            return Match(REJECTED, 0.0, (f"attribute_conflict:{dimension}",))
    wanted, offered = tokens(candidate_name), set(tokens(listing_title))
    if not wanted:
        return Match(REJECTED, 0.0, ("empty_candidate",))
    coverage = sum(1 for t in wanted if t in offered or (len(t) > 4 and any(o.startswith(t[:5]) for o in offered))) / len(wanted)
    ratio = SequenceMatcher(None, " ".join(wanted), " ".join(tokens(listing_title))).ratio()
    score = round(0.7 * coverage + 0.3 * ratio + (0.05 if "brand_equal" in reasons else 0.0), 3)
    reasons += [f"coverage={coverage:.2f}", f"ratio={ratio:.2f}"]
    # Short names carry their defining word in few tokens ("espejo maquillaje luz led"):
    # missing any one of them turns a different product into a false match.
    required = 1.0 if len(wanted) <= 4 else 0.8
    if score >= PROBABLE_THRESHOLD and coverage >= required:
        return Match(PROBABLE, min(score, 0.99), tuple(reasons))
    return Match(REJECTED, score, tuple(reasons + ["similar_not_equivalent" if score >= 0.45 else "insufficient_similarity"]))

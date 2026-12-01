"""Conservative pre-screening of raw market listings: confirmed, probable or rejected.

Complements ``matching`` (reviewed, attribute-normalized proposals and
``approve_pair``): this module only triages raw search results so that
'probable' pairs can be sent to that existing human review flow.

* confirmed: identical valid GTIN (or an explicit human decision recorded elsewhere).
* probable: high textual similarity, no brand or attribute conflict. Needs review.
* rejected: different GTIN, conflicting brand, conflicting measured attribute
  (e.g. 500 ml vs 1 L) or insufficient similarity. Similar is not equivalent.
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
    "piezas": ("count", 1), "pcs": ("count", 1), "unidades": ("count", 1), "und": ("count", 1), "uds": ("count", 1),
}
MEASURE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(" + "|".join(sorted(UNITS, key=len, reverse=True)) + r")\b")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return " ".join(re.sub(r"[^a-z0-9.,]+", " ", text).split())


def tokens(text: str) -> list[str]:
    # Measurements are compared separately by ``measures``; drop them from text similarity.
    words = [w.strip(".,") for w in MEASURE.sub(" ", normalize(text)).split()]
    return [w for w in words if w and w not in STOPWORDS and (len(w) > 1 or w.isdigit())]


def measures(text: str) -> dict[str, set[float]]:
    found: dict[str, set[float]] = {}
    for raw, unit in MEASURE.findall(normalize(text)):
        dimension, factor = UNITS[unit]
        found.setdefault(dimension, set()).add(round(float(raw.replace(",", ".")) * factor, 3))
    return found


def _conflict(a: dict, b: dict) -> str | None:
    for dimension in a.keys() & b.keys():
        if not any(abs(x - y) <= 0.1 * max(x, y) for x in a[dimension] for y in b[dimension]):
            return dimension
    return None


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
    dimension = _conflict(measures(candidate_name), measures(listing_title))
    if dimension:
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

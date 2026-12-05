"""BIF-02A: in-process handoff of a verified, closed synthetic census.

No connector, network, credentials, new scheduler or observed-mode entry point.
The existing durable receipt ledger is the source of truth. Rebuild this
immutable batch on demand (including after restart); no manual JSON exchange.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import json

from .research_local_history import verified_round
from .storage import encode

MAX_PILOT_ROWS = 100


@dataclass(frozen=True, slots=True)
class CaptureRow:
    external_id: str
    captured_at: int
    page_sha256: str
    payload: str

    def fields(self) -> dict:
        """Fresh copy of the original validated connector fields."""
        return json.loads(self.payload)


@dataclass(frozen=True, slots=True)
class CaptureBatch:
    census: str
    store: str
    digest: str
    state: str
    pages: int
    first_at: int
    last_at: int
    rows: tuple[CaptureRow, ...]

    @property
    def mode(self) -> str:
        return "synthetic"

    @property
    def coverage_verified(self) -> bool:
        return False

    @property
    def provider_queries(self) -> int:
        return 0

    def summary(self) -> dict:
        return {
            "schema": "bakata-bif-capture-v1",
            "census": self.census,
            "store": self.store,
            "source_digest": self.digest,
            "mode": self.mode,
            "state": self.state,
            "pages_archived": self.pages,
            "unique_products_observed": len(self.rows),
            "first_captured_at": datetime.fromtimestamp(self.first_at, timezone.utc).isoformat(),
            "last_captured_at": datetime.fromtimestamp(self.last_at, timezone.utc).isoformat(),
            "coverage_verified": False,
            "provider_total_verified": False,
            "global_snapshot": False,
            "provider_queries": 0,
            "commercial_authorized": False,
        }


def prepare_fixture(census, *, now: int) -> CaptureBatch:
    """Reverify receipts, scope, ordering and digests via INT-18 history.

    A closed page-ceiling round is allowed as partial evidence. Open,
    uncertain or tampered rounds fail in verified_round. Reject oversize
    batches instead of silently truncating or claiming complete coverage.
    No price conversion, stock eligibility or approvals are inferred.
    """
    state, digest, first_at, last_at, rows = verified_round(census, now=now)
    if len(rows) > MAX_PILOT_ROWS:
        raise ValueError("BIF pilot exceeds 100 observations")
    result = tuple(CaptureRow(row["external_id"], at, sha, encode(row))
                   for row, at, sha in rows)
    return CaptureBatch(state["census"], state["store"], digest, state["state"],
                        state["next_page"] - 1, first_at, last_at, result)

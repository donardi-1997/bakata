"""BIF-11B.2: trusted child-process CI receipt adapter, no live authorization.

No signature or human authentication is claimed. Only the local CI harness
may supply a receipt directly from the isolated WP-CLI child.
"""
import os

from .bif_ledger import _run_id
from .bif_market import _digest
from .bif_reviews import FixtureReviewLedger

CHALLENGE_KEYS = {"schema", "nonce", "run_id", "candidate_id",
                  "preview_digest", "previous_sha256", "wordpress_user_id"}
INTENT_KEYS = {"schema", "mode", "wordpress_user_id", "candidate_id", "action",
               "preview_digest", "wordpress_principal_checked", "human_verified",
               "decision_persisted", "commercial_authorized", "spend_authorized",
               "execution_authorized", "woo_mutation"}


def persist_fixture_intent(reviews, funnel, run_id, assumptions, *, budget,
                           challenge, receipt, now):
    if os.environ.get("BAKATA_CI_FIXTURES") != "1" or type(reviews) is not FixtureReviewLedger:
        raise ValueError("Private CI fixture review only")
    if (type(challenge) is not dict or set(challenge) != CHALLENGE_KEYS
            or challenge["schema"] != "bakata-bif-ci-challenge-v1"
            or challenge["run_id"] != run_id):
        raise ValueError("Invalid challenge")
    for key in ("nonce", "run_id", "preview_digest", "previous_sha256"):
        _run_id(challenge[key])
    actor = challenge["wordpress_user_id"]
    if type(actor) is not int or not 1 <= actor <= 2147483647:
        raise ValueError("Bounded fixture principal required")
    if (type(receipt) is not dict or set(receipt) != {"schema", "challenge", "intent"}
            or receipt["schema"] != "bakata-bif-ci-receipt-v1"
            or type(receipt["challenge"]) is not dict
            or _digest(receipt["challenge"]) != _digest(challenge)):
        raise ValueError("CI challenge mismatch")
    intent = receipt["intent"]
    if (type(intent) is not dict or set(intent) != INTENT_KEYS
            or intent["schema"] != "bakata-bif-ci-identity-intent-v1"
            or intent["mode"] != "synthetic"
            or type(intent["wordpress_user_id"]) is not int
            or intent["wordpress_user_id"] != actor
            or intent["candidate_id"] != challenge["candidate_id"]
            or intent["preview_digest"] != challenge["preview_digest"]
            or intent["action"] != "accept-for-fixture-review"
            or intent["wordpress_principal_checked"] is not True
            or any(intent[key] is not False for key in (
                "human_verified", "decision_persisted", "commercial_authorized",
                "spend_authorized", "execution_authorized", "woo_mutation"))):
        raise ValueError("Invalid CI fixture intent")
    # record recomputes the terminal proposal and compares the history head
    # within its transaction. The challenge nonce deterministically maps to
    # an event ID; a replay cannot create another record.
    return reviews.record(funnel, run_id, challenge["candidate_id"], assumptions,
                          budget=budget, now=now, event_id="fixture-ci-"+challenge["nonce"],
                          action=intent["action"], actor_ref="fixture-wp-"+str(actor),
                          reason_ref="fixture-receipt-"+_digest(receipt),
                          expected_preview=challenge["preview_digest"],
                          expected_previous=challenge["previous_sha256"])

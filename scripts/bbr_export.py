"""Prepare a single reviewed BAB reply. No network writes or ACK mutations."""
import json
from pathlib import Path

import bab


def prepare_reply(root, *, request_id, reply_id):
    root = bab.validate_root(Path(root))
    for value in (request_id, reply_id):
        if not isinstance(value, str) or not bab.MESSAGE_ID.fullmatch(value):
            raise ValueError("invalid message identifier")
    with bab.file_lock(root / ".agents.lock"):
        with bab.file_lock(root / ".messages.lock"):
            bab.validate_agent("A0", root)
            bab.validate_agent("A2", root)
            receipt = json.loads((root / "bbr-receipts" /
                                  (request_id + ".json")).read_text(encoding="utf-8"))
            if (receipt.get("schema") != "bakata-bbr-receipt-v1"
                    or receipt.get("id") != request_id):
                raise ValueError("invalid import receipt")
            request = bab.find_message(root, "A2", request_id)
            reply = bab.find_message(root, "A0", reply_id)
            if not request or not reply:
                raise ValueError("missing request or reply")
            if (request["sender"], request["recipient"]) != ("A0", "A2"):
                raise ValueError("invalid request route")
            if (reply["sender"], reply["recipient"]) != ("A2", "A0"):
                raise ValueError("invalid reply route")
            if (reply["type"] not in ("response", "ack", "blocker", "handoff")
                    or reply["correlation_id"] != request["correlation_id"]
                    or request_id not in reply["references"]):
                raise ValueError("reply is not correlated to imported request")
            payload = {
                "schema": "bakata-bbr-reply-v1",
                "request_id": request_id, "id": reply_id,
                "correlation_id": reply["correlation_id"],
                "sender": "A2", "recipient": "A0",
                "type": reply["type"], "timestamp": reply["timestamp"],
                "subject": reply["subject"], "content": reply["content"],
            }
            bab.assert_no_secrets("\n".join(payload.values()))
            # This is a preview, not clearance to disclose. Human review is
            # mandatory because heuristic secret detection cannot detect all PII.
            return {"status": "review-required", "payload": payload}

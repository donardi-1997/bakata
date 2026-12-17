"""Prepare a single reviewed BAB reply. No network writes or ACK mutations."""
import json
import re
import unicodedata
from pathlib import Path

import bab
import bbr_fs
import bbr
import bbr_report


def validate_export_text(text):
    """Conservative screening; explicit human review remains mandatory."""
    normalized = unicodedata.normalize("NFKC", text)
    normalized.encode("utf-8", errors="strict")
    if any(unicodedata.category(c) in ("Cf", "Cs") for c in normalized):
        raise ValueError("unsupported export characters")
    patterns = (
        r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b",
        r"(?i)(?:[a-z]:[\\/]|\\\\|/(?:home|users|mnt|var|tmp|root|etc|opt|private)/)",
        r"(?i)\b(?:file|smb)://",
        r"(?<!\w)\+?\d(?:[ .()-]*\d){7,14}(?!\w)",
        r"(?i)\b(?:password|passwd|token|secret|cedula|cédula|passport)\s*[:=]",
    )
    if any(re.search(pattern, normalized) for pattern in patterns):
        raise ValueError("potential sensitive export content")
    bab.assert_no_secrets(normalized)


# Remote status vocabulary is intentionally independent of local free text.
EXPORT_STATUS = {
    "response": ("Response available", "Local response recorded"),
    "ack": ("Acknowledged", "Local acknowledgement recorded"),
    "blocker": ("Blocked", "Local blocker recorded"),
    "handoff": ("Handoff available", "Local handoff recorded"),
}


def prepare_reply(root, *, request_id, reply_id, full_text=False, structured=False):
    if structured and full_text:
        raise ValueError("conflicting export modes")
    root = bab.validate_root(bbr_fs.check_tree(Path(root)))
    for value in (request_id, reply_id):
        if not isinstance(value, str) or not bab.MESSAGE_ID.fullmatch(value):
            raise ValueError("invalid message identifier")
    bab.validate_agent("A0", root)
    receipt = json.loads((root / "bbr-receipts" /
                          (request_id + ".json")).read_text(encoding="utf-8"))
    if (receipt.get("schema") != "bakata-bbr-receipt-v1"
            or receipt.get("id") != request_id):
        raise ValueError("invalid import receipt")
    requests = [m for agent in sorted(bbr.REMOTE_AGENTS)
                if agent in bab.load_agents(root)
                for m in [bab.find_message(root, agent, request_id)] if m]
    if len(requests) != 1:
        raise ValueError("request not uniquely routed")
    request = requests[0]
    agent = request["recipient"]
    bab.validate_agent(agent, root)
    reply = bab.find_message(root, "A0", reply_id)
    if not request or not reply:
        raise ValueError("missing request or reply")
    if request["sender"] != "A0" or agent not in bbr.REMOTE_AGENTS:
        raise ValueError("invalid request route")
    if (reply["sender"], reply["recipient"]) != (agent, "A0"):
        raise ValueError("invalid reply route")
    if (reply["type"] not in ("response", "ack", "blocker", "handoff")
            or reply["correlation_id"] != request["correlation_id"]
            or request_id not in reply["references"]):
        raise ValueError("reply is not correlated to imported request")
    payload = {
        "schema": "bakata-bbr-reply-v1",
        "request_id": request_id, "id": reply_id,
        "correlation_id": reply["correlation_id"],
        "sender": agent, "recipient": "A0",
        "type": reply["type"], "timestamp": reply["timestamp"],
        "subject": EXPORT_STATUS[reply["type"]][0],
        "content": EXPORT_STATUS[reply["type"]][1],
    }
    if structured:
        report = bbr_report.parse_report(reply["content"])
        payload["subject"] = "Structured report"
        payload["content"] = json.dumps(report, sort_keys=True, separators=(",", ":"))
    if full_text is True:
        for field, limit in (("subject", 200), ("content", 4000)):
            value = reply[field]
            if not isinstance(value, str) or len(value) > limit:
                raise ValueError("export text exceeds limit")
            payload[field] = value
    bab.assert_no_secrets("\n".join(payload.values()))
    for field in ("subject", "content"):
        validate_export_text(payload[field])
    # Full text is opt-in and must be reviewed as an exact payload.
    return {"status": "review-required", "payload": payload}

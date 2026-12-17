"""Read-only per-agent BBR diagnostics: requests, replies, dispatches, exports.

It inspects the local BAB bus and the BBR custody directories and prints a
bounded JSON summary. It never publishes, dispatches, mutates the bus or
reads remote content; credentials and message bodies are not echoed.
"""
import argparse
import json
from pathlib import Path

import bab
import bbr
import bbr_fs

SCHEMA = "bakata-bbr-diagnostics-v1"
MAX_FILE_BYTES = 8192
MESSAGE_KINDS = {"request": "requests", "response": "responses", "ack": "acks",
                 "blocker": "blocks", "handoff": "handoffs"}


def _counter():
    return {"requests": 0, "responses": 0, "acks": 0, "blocks": 0, "handoffs": 0,
            "dispatched": 0, "export_intents": 0, "export_receipts": 0,
            "export_pending": 0}


def _read_json(path):
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def diagnose(root):
    """Per-agent state summary; a read failure is reported, never hidden."""
    root = bab.validate_root(bbr_fs.check_tree(Path(root)))
    agents = {agent: _counter() for agent in sorted(bbr.REMOTE_AGENTS)}
    unreadable = []
    request_agent = {}
    for mailbox in sorted(set(agents) | {"A0"}):
        try:
            rows = bab.read_inbox(root, mailbox, include_acked=True)
        except (OSError, ValueError):
            unreadable.append(mailbox)
            continue
        # read_inbox returns (messages, ...) today; accept a plain list too.
        messages = rows[0] if isinstance(rows, tuple) and rows else rows
        if not isinstance(messages, list):
            unreadable.append(mailbox)
            continue
        for message in messages:
            if not isinstance(message, dict):
                continue
            message_id = message.get("id")
            kind = MESSAGE_KINDS.get(message.get("type"))
            if kind is None or not isinstance(message_id, str):
                continue
            if kind == "requests":
                agent = message.get("recipient")
                request_agent[message_id] = agent
            else:
                # Replies live in the recipient's (A0) mailbox: attribute them
                # to the agent that sent them.
                agent = message.get("sender")
            if agent in agents:
                agents[agent][kind] += 1
    dispatch = root / "bbr-dispatch"
    if dispatch.is_dir():
        for path in sorted(dispatch.glob("*.json")):
            if _read_json(path) is None:
                continue
            agent = request_agent.get(path.stem)
            if agent in agents:
                agents[agent]["dispatched"] += 1
    exports = root / "bbr-exports"
    if exports.is_dir():
        for path in sorted(exports.glob("*.json")):
            record = _read_json(path)
            agent = request_agent.get(record.get("request_id")) if record else None
            if agent not in agents:
                continue
            agents[agent]["export_intents"] += 1
            if path.with_suffix(".receipt").is_file():
                agents[agent]["export_receipts"] += 1
            else:
                agents[agent]["export_pending"] += 1
    totals = {key: sum(counter[key] for counter in agents.values())
              for key in _counter()}
    return {
        "schema": SCHEMA,
        "stop": (root / "bbr.stop").exists(),
        "agents": agents,
        "totals": totals,
        "unreadable_mailboxes": unreadable,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    args = parser.parse_args()
    print(json.dumps(diagnose(args.root), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

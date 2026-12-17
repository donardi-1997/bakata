"""Read-only observation of an uncertain send; never authorizes replay."""
import json
from pathlib import Path
import bab
import bbr_fs
import bab_native_writer as writer

def inspect(root, raw):
    return _inspect(root, raw, frozenset())


def _inspect(root, raw, held_guards):
    args = writer.decode(raw)
    root = bab.validate_root(bbr_fs.check_tree(Path(root)))
    ident = args["message_id"]
    dirs = [(agent, bab.inbox_dir(root, agent)) for agent in bab.load_agents(root)]
    dirs.append(("*", bab.broadcast_dir(root)))
    matches = []
    invalid = False
    guards = sorted(str(p.relative_to(root)) for p in root.rglob("*.mutex")
                    if p.relative_to(root) not in held_guards)
    for recipient, directory in dirs:
        if not directory.is_dir():
            invalid = True
            continue
        for path in directory.glob("*.json"):
            try:
                if path.stat().st_size > writer.LIMIT * 2:
                    raise ValueError("oversized record")
                message = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=writer.unique)
                bab.validate_message(message)
            except (OSError, ValueError, TypeError, RecursionError):
                invalid = True
                continue
            if message["id"] == ident or ident in path.name:
                matches.append((recipient, path, message))
    result = {"id": ident, "count": len(matches), "guards": guards,
              "replay_authorized": False, "agent_state_confirmed": False}
    if invalid or len(matches) > 1:
        return dict(result, status="conflict")
    if matches:
        recipient, path, message = matches[0]
        expected_recipient = "*" if args["message_type"] == "broadcast" else args["recipient"]
        if recipient != expected_recipient or path.name != bab.message_filename(message):
            return dict(result, status="conflict")
        for key, value in args.items():
            field = {"message_id":"id","message_type":"type"}.get(key,key)
            if field == "recipient":
                value = expected_recipient
            if message[field] != value:
                return dict(result, status="conflict")
        result["message"] = message
    if guards:
        return dict(result, status="recovery-required")
    return dict(result, status="published" if matches else "not-found")

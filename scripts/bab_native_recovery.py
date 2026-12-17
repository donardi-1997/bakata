"""Conservative recovery planning; no mutation or replay authority."""
import hashlib
import json
from pathlib import Path
import bab
import bbr_fs
import bab_native_writer as writer
import bab_native_reconcile as reconcile

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")

def preview(root, raw):
    args = writer.decode(raw)
    root = bab.validate_root(bbr_fs.check_tree(Path(root)))
    observed = reconcile.inspect(root, raw)
    result = {"id": args["message_id"], "replay_authorized": False,
              "mutation_authorized": False, "agent_state_confirmed": False,
              "observation": observed["status"]}
    if observed["status"] != "published":
        return dict(result, status="blocked")
    path = bbr_fs.check_path(bab.state_path(root, args["sender"]))
    if not path.is_file():
        return dict(result, status="blocked", reason="missing-state")
    before = path.read_bytes()
    if len(before) > writer.LIMIT:
        return dict(result, status="blocked", reason="oversized-state")
    state = json.loads(before.decode("utf-8"), object_pairs_hook=writer.unique)
    bab.validate_state(state)
    if state["agent"] != args["sender"]:
        return dict(result, status="blocked", reason="wrong-agent")
    stamp = observed["message"]["timestamp"]
    activity = state.get("last_activity")
    if activity is not None:
        bab.parse_timestamp(activity)
    if activity and activity >= stamp:
        return dict(result, status="no-repair-indicated")
    proposed = dict(state, last_activity=stamp,
                    updated_at=max(state["updated_at"], stamp))
    bab.validate_state(proposed)
    if path.read_bytes() != before or reconcile.inspect(root, raw) != observed:
        return dict(result, status="blocked", reason="observation-changed")
    plan = {"schema":"bab-state-recovery-plan-v1",
            "id":args["message_id"],"sender":args["sender"],
            "request_sha256":hashlib.sha256(canonical(args)).hexdigest(),
            "message_sha256":hashlib.sha256(canonical(observed["message"])).hexdigest(),
            "state_sha256":hashlib.sha256(before).hexdigest(),
            "proposed_state":proposed}
    return dict(result, status="review-required", plan=plan,
                plan_sha256=hashlib.sha256(canonical(plan)).hexdigest())

"""Conservative recovery planning; no mutation or replay authority."""
import hashlib
import json
import os
import hmac
from contextlib import ExitStack
from pathlib import Path
import bab
import bbr_fs
import bab_native_writer as writer
import bab_native_reconcile as reconcile

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")

def preview(root, raw):
    return _preview(root, raw, reconcile.inspect)


def _preview(root, raw, inspect):
    args = writer.decode(raw)
    root = bab.validate_root(bbr_fs.check_tree(Path(root)))
    observed = inspect(root, raw)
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
    if path.read_bytes() != before or inspect(root, raw) != observed:
        return dict(result, status="blocked", reason="observation-changed")
    plan = {"schema":"bab-state-recovery-plan-v1",
            "id":args["message_id"],"sender":args["sender"],
            "request_sha256":hashlib.sha256(canonical(args)).hexdigest(),
            "message_sha256":hashlib.sha256(canonical(observed["message"])).hexdigest(),
            "state_sha256":hashlib.sha256(before).hexdigest(),
            "proposed_state":proposed}
    return dict(result, status="review-required", plan=plan,
                plan_sha256=hashlib.sha256(canonical(plan)).hexdigest())


def apply(root, raw, approved_sha256, *, authorized=False):
    """Candidate native-only repair; caller must establish trusted root and quiescence."""
    if os.name != "nt" or authorized is not True:
        raise ValueError("native Windows and explicit authorization required")
    if not isinstance(approved_sha256, str) or len(approved_sha256) != 64:
        raise ValueError("invalid approved digest")
    args = writer.decode(raw)
    root = bab.validate_root(bbr_fs.check_tree(Path(root)))
    initial = preview(root, raw)
    if initial["status"] != "review-required" or not hmac.compare_digest(initial["plan_sha256"], approved_sha256):
        raise ValueError("proposal not approved or changed")
    locks = [root / ".agents.lock", root / ".messages.lock",
             bab.state_path(root, args["sender"]).parent / ".state.lock"]
    held = frozenset(p.with_name(p.name + ".mutex").relative_to(root) for p in locks)
    with bab._pin_windows_directory(root, create=False), ExitStack() as stack:
        for lock in locks:
            stack.enter_context(bab.file_lock(lock))
        current = _preview(root, raw, lambda r, b: reconcile._inspect(r, b, held))
        if current["status"] != "review-required" or not hmac.compare_digest(current["plan_sha256"], approved_sha256):
            raise ValueError("proposal changed under lock")
        path = bbr_fs.check_path(bab.state_path(root, args["sender"]))
        proposed = current["plan"]["proposed_state"]
        if hashlib.sha256(path.read_bytes()).hexdigest() != current["plan"]["state_sha256"]:
            raise ValueError("state changed before write")
        bab.write_json_atomic(path, proposed)
        if bab.read_state(root, args["sender"]) != proposed:
            raise RuntimeError("repair persistence unconfirmed")
    return {"status":"state-repaired","id":args["message_id"],
            "plan_sha256":approved_sha256,"replay_authorized":False,
            "agent_state_confirmed":False}

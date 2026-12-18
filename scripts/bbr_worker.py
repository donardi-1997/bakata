"""Supervised BBR worker: bounded cycles, explicit dispatch, reviewed text only."""
import argparse
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import subprocess
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
import uuid

import bab
import bbr
import re
import bbr_discover
import bbr_fs
import bbr_identity
import bbr_opencode
import bbr_publish


def session_route(root, agent, session, model):
    if agent not in bbr.REMOTE_AGENTS:
        raise ValueError("unsupported recipient")
    path = bbr_fs.check_path(root / "bbr-sessions.json")
    if not path.exists():
        return (session, model) if agent == "A2" else None
    if path.stat().st_size > 8192:
        raise ValueError("oversized session registry")
    routes = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=bbr_opencode.bbr_unique)
    if not isinstance(routes, dict) or not set(routes) <= bbr.REMOTE_AGENTS:
        raise ValueError("invalid session registry")
    seen = set()
    for route in routes.values():
        if (not isinstance(route, dict) or set(route) != {"session", "model"}
                or not isinstance(route["session"], str) or not isinstance(route["model"], str)
                or not re.fullmatch(r"ses_[A-Za-z0-9]+", route["session"])
                or not re.fullmatch(r"opencode/[A-Za-z0-9_.-]+-free(?:#[A-Za-z0-9_.-]+)?", route["model"])
                or route["session"] in seen):
            raise ValueError("invalid or duplicate session route")
        seen.add(route["session"])
    route = routes.get(agent)
    return (route["session"], route["model"]) if route else None


def _request_replies(root, rid, agent):
    """A0-mailbox replies to one request, including acked messages."""
    messages, invalid = bab.read_inbox(root, "A0", include_acked=True)
    if invalid:
        raise ValueError("invalid A0 mailbox")
    return [m for m in messages if m["sender"] == agent
            and m["recipient"] == "A0" and m["type"] in ("response", "blocker", "handoff")
            and rid in m["references"]]


def _collect_items(root, scan, policy):
    """Imported requests plus reply-only receipts retained after dispatch TTL."""
    raw = scan.get("results") if isinstance(scan, dict) else None
    items = [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
    known = {item.get("id") for item in items}
    receipts = root / "bbr-receipts"
    if receipts.is_dir():
        for path in receipts.glob("*.json"):
            rid = path.stem
            if rid in known or not (root / "bbr-dispatch" / (rid + ".json")).is_file():
                continue
            try:
                if str(uuid.UUID(rid)) != rid or path.stat().st_size > 8192:
                    continue
                receipt = json.loads(path.read_text(encoding="utf-8"))
                transport = receipt["transport"]
                if (receipt["schema"] != "bakata-bbr-receipt-v1" or receipt["id"] != rid
                        or transport["repository_id"] != policy["repository_id"]
                        or transport["author_id"] != policy["author_id"]
                        or type(transport["issue_number"]) is not int
                        or transport["issue_number"] <= 0):
                    continue
                for agent in sorted(bbr.REMOTE_AGENTS):
                    message = bab.find_message(root, agent, rid)
                    if message and message["sender"] == "A0" and message["recipient"] == agent and message["type"] == "request":
                        items.append({"id": rid, "agent": agent, "issue": transport["issue_number"],
                                      "status": "reply-only"})
                        known.add(rid)
                        break
            except (ValueError, OSError, KeyError, TypeError):
                continue
    return items


def _publish_reply(root, item, reply, *, policy, publish_status,
                   publish_reviewed, publish_structured):
    """Review (and only with approval publish) one reply.

    Returns a bounded result entry, or None when a stop was requested.
    """
    rid = item["id"]
    reply_id = reply["id"]
    intent = root / "bbr-exports" / (reply_id + ".json")
    if intent.exists():
        return {"request": rid, "reply": reply_id, "export": "existing-intent"}
    structured = False
    if publish_structured:
        try:
            reviewed = bbr_publish.preview(root, rid, reply_id, structured=True)
            structured = True
        except ValueError:
            pass
    if not structured:
        try:
            reviewed = bbr_publish.preview(root, rid, reply_id, full_text=True)
        except ValueError:
            return {"request": rid, "reply": reply_id, "export": "review-blocked"}
    approved = structured
    if publish_reviewed and not structured:
        approval = bbr_fs.check_path(root / "bbr-approved" / (reply_id + ".sha256"))
        if approval.is_file() and approval.stat().st_size <= 66:
            approved = approval.read_text(encoding="ascii").strip() == reviewed["sha256"]
    if publish_status and not approved:
        return {"request": rid, "reply": reply_id, "export": "review-required",
                "sha256": reviewed["sha256"]}
    if (root / "bbr.stop").exists():
        return None
    result = bbr_publish.publish(
        root, repository=policy["repository"], repository_id=policy["repository_id"],
        author_id=policy["author_id"], publisher_id=policy["publisher_id"],
        issue_number=item["issue"], request_id=rid, reply_id=reply_id,
        approved_sha256=reviewed["sha256"], now=datetime.now(timezone.utc),
        apply=approved, full_text=not structured, structured=structured)
    # Publish only an independently approved exact digest.
    return {"request": rid, "reply": reply_id, "export": result["status"],
            "sha256": reviewed["sha256"]}


def cycle(root, *, cli, session, model, apply=False, dispatch_enabled=False, publish_status=False, publish_reviewed=False, publish_structured=False, export_only=False):
    root = bab.validate_root(bbr_fs.check_tree(Path(root)))
    if (root / "bbr.stop").exists():
        return {"status": "stopped"}
    policy = bbr_identity.load_policy(root)
    scan = bbr_discover.discover(root, apply=apply)
    if scan["status"] != "scan-complete":
        return scan
    results = []
    pending = []
    selected = set()
    if not apply:
        return {"status": "cycle-complete", "scan": scan, "results": results}
    # Imported requests retain reply custody after their dispatch TTL expires.
    items = _collect_items(root, scan, policy)
    for item in items:
        if (root / "bbr.stop").exists():
            break
        if item["status"] not in ("imported", "already-imported", "reply-only"):
            continue
        rid = item["id"]
        agent = item["agent"]
        replies = _request_replies(root, rid, agent)
        if not replies:
            if export_only or item["status"] == "reply-only":
                continue
            route = session_route(root, agent, session, model)
            if route is None:
                results.append({"request": rid, "agent": agent, "dispatch": "session-unconfigured"})
                continue
            if (root / "bbr-dispatch" / (rid + ".json")).exists():
                results.append({"request": rid, "agent": agent, "dispatch": "already-attempted"})
                continue
            if not dispatch_enabled:
                result = bbr_opencode.dispatch(root, rid, cli=cli, session=route[0],
                                              model=route[1], agent=agent, apply=False)
                results.append({"request": rid, "agent": agent, "dispatch": result["status"]})
                continue
            if agent in selected:
                continue
            selected.add(agent)
            pending.append((rid, agent, route))
            continue
        for reply in replies:
            if (root / "bbr.stop").exists():
                break
            outcome = _publish_reply(
                root, item, reply, policy=policy, publish_status=publish_status,
                publish_reviewed=publish_reviewed,
                publish_structured=publish_structured)
            if outcome is not None:
                results.append(outcome)
    def run_dispatch(job):
        rid, agent, route = job
        try:
            result = bbr_opencode.dispatch(root, rid, cli=cli, session=route[0],
                                          model=route[1], agent=agent, apply=dispatch_enabled)
            return {"request": rid, "agent": agent, "dispatch": result["status"]}
        except (ValueError, OSError, subprocess.SubprocessError, bab.BabError, RuntimeError) as exc:
            attempted = (root / "bbr-dispatch" / (rid + ".json")).exists()
            return {"request": rid, "agent": agent,
                    "dispatch": "unconfirmed" if attempted else "agent-blocked",
                    "error_type": type(exc).__name__}

    if pending and not (root / "bbr.stop").exists():
        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = [pool.submit(run_dispatch, job) for job in pending]
            outstanding = set(futures)
            while outstanding:
                done, outstanding = wait(outstanding, timeout=15, return_when=FIRST_COMPLETED)
                for future in done:
                    results.append(future.result())
                if not (root / "bbr.stop").exists():
                    try:
                        # Only the supervisor publishes; never start another dispatch here.
                        publication = cycle(root, cli=cli, session=session, model=model,
                                            apply=True, dispatch_enabled=False,
                                            publish_status=publish_status,
                                            publish_reviewed=publish_reviewed,
                                            publish_structured=publish_structured,
                                            export_only=True)
                        results.extend(item for item in publication.get("results", [])
                                       if "export" in item and item["export"] != "existing-intent")
                    except (ValueError, OSError, subprocess.SubprocessError, bab.BabError, RuntimeError) as exc:
                        results.append({"export": "publication-blocked", "error_type": type(exc).__name__})
    return {"status": "cycle-complete", "scan": scan, "results": results}


def publication_pass(root, *, scan=None, publish_status=False,
                      publish_reviewed=False, publish_structured=False):
    """Review/publish replies without dispatching any agent.

    Reuses the same item collection and reply path as ``cycle`` so compact
    (structured) and full-text replies are exported independently of agent
    execution. ``scan`` is the optional discovery result of the pass; reply
    custody from receipts is still considered without it.
    """
    root = bab.validate_root(bbr_fs.check_tree(Path(root)))
    if (root / "bbr.stop").exists():
        return {"status": "stopped", "results": []}
    policy = bbr_identity.load_policy(root)
    items = _collect_items(root, scan if isinstance(scan, dict) else {"results": []}, policy)
    results = []
    for item in items:
        if (root / "bbr.stop").exists():
            break
        if item.get("status") not in ("imported", "already-imported", "reply-only"):
            continue
        for reply in _request_replies(root, item["id"], item["agent"]):
            if (root / "bbr.stop").exists():
                break
            outcome = _publish_reply(
                root, item, reply, policy=policy, publish_status=publish_status,
                publish_reviewed=publish_reviewed,
                publish_structured=publish_structured)
            if outcome is not None:
                results.append(outcome)
    return {"status": "publication-complete", "results": results}


def record_cycle(root, result):
    """Persist only bounded operational metadata, never message bodies."""
    root = bab.validate_root(bbr_fs.check_tree(Path(root)))
    path = bbr_fs.check_path(root / "bbr-worker-last.json")
    allowed = {"issue", "id", "agent", "status", "request", "reply", "dispatch", "export", "sha256", "error_type"}
    def project(items):
        return [{k: v for k, v in item.items() if k in allowed}
                for item in items[:200] if isinstance(item, dict)]
    scan = result.get("scan")
    scan_results = scan.get("results") if isinstance(scan, dict) else None
    results = result.get("results")
    snapshot = {
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": result["status"],
        "scan": project(scan_results if isinstance(scan_results, list) else []),
        "results": project(results if isinstance(results, list) else []),
    }
    if type(result.get("pass")) is int and 1 <= result["pass"] <= 10000:
        snapshot["pass"] = result["pass"]
    if isinstance(result.get("active"), list):
        snapshot["active"] = [agent for agent in result["active"][:20]
                              if isinstance(agent, str)]
    if isinstance(result.get("launched"), list):
        snapshot["launched"] = project(result["launched"])
    if isinstance(result.get("errors"), list):
        snapshot["errors"] = [
            {key: value for key, value in entry.items()
             if key in ("agent", "request", "request_id", "stage", "error", "error_type")}
            for entry in result["errors"][:200] if isinstance(entry, dict)]
    if isinstance(result.get("counters"), dict):
        snapshot["counters"] = {
            key: value for key, value in sorted(result["counters"].items())
            if isinstance(key, str) and type(value) is int and 0 <= value <= 10 ** 9}
    with bab.file_lock(root / ".bbr-worker-log.lock"):
        bbr_fs.check_path(path)
        bab.write_json_atomic(path, snapshot)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", required=True)
    p.add_argument("--cli", required=True)
    p.add_argument("--session")
    p.add_argument("--model")
    p.add_argument("--apply-import", action="store_true")
    p.add_argument("--enable-dispatch", action="store_true")
    p.add_argument("--publish-status", action="store_true", help="deprecated: review only")
    p.add_argument("--publish-reviewed", action="store_true")
    p.add_argument("--publish-structured", action="store_true")
    p.add_argument("--cycles", type=int, default=1)
    p.add_argument("--interval", type=int, default=60)
    p.add_argument("--continuous", action="store_true",
                   help="bounded concurrent scheduler over bbr-sessions.json")
    a = p.parse_args()
    if not 1 <= a.cycles <= 60 or not 30 <= a.interval <= 3600:
        p.error("bounded cycles and interval required")
    if a.continuous:
        if not a.apply_import or not a.enable_dispatch or a.session is not None or a.model is not None:
            p.error("continuous dispatch requires --apply-import, --enable-dispatch and per-agent routes")
        if sys.platform != "win32":
            p.error("native Windows required")
        import bbr_scheduler
        try:
            routes = bbr_scheduler.load_session_routes(a.root)

            def prepare():
                # One bounded remote import per pass (errors are isolated by serve).
                return bbr_discover.discover(a.root, apply=True)

            def publish(scan):
                # Reply review/publication is independent of agent dispatch.
                return publication_pass(
                    a.root, scan=scan, publish_status=a.publish_status,
                    publish_reviewed=a.publish_reviewed,
                    publish_structured=a.publish_structured)

            result = bbr_scheduler.serve_worker(
                a.root,
                launcher=bbr_scheduler.worker_launcher(a.root, cli=a.cli, session_routes=routes),
                stop=lambda: (Path(a.root) / "bbr.stop").exists(),
                passes=a.cycles, sleep=time.sleep, interval=a.interval,
                prepare=prepare, publish=publish,
                record=lambda report: record_cycle(a.root, report))
        except Exception as exc:
            print(json.dumps({"status": "blocked", "error": type(exc).__name__}), flush=True)
            return 2
        print(json.dumps(result), flush=True)
        return 0
    if a.session is None or a.model is None:
        p.error("--session and --model are required unless --continuous")
    if (a.publish_status or a.publish_reviewed or a.publish_structured) and not a.apply_import:
        p.error("status publication requires explicit apply-import")
    if a.enable_dispatch and (not a.apply_import or a.cycles != 1):
        p.error("dispatch requires explicit import and a single supervised cycle")
    if a.apply_import and sys.platform != "win32":
        p.error("native Windows required")
    try:
        for i in range(a.cycles):
            result = cycle(a.root, cli=a.cli, session=a.session, model=a.model,
                           apply=a.apply_import, dispatch_enabled=a.enable_dispatch, publish_status=a.publish_status, publish_reviewed=a.publish_reviewed, publish_structured=a.publish_structured)
            if a.apply_import:
                record_cycle(a.root, result)
            print(json.dumps(result), flush=True)
            if result["status"] == "stopped" or (Path(a.root) / "bbr.stop").exists():
                break
            if i + 1 < a.cycles:
                time.sleep(a.interval)
        return 0
    except Exception as exc:
        if a.apply_import:
            try:
                record_cycle(a.root, {"status": "blocked", "results": [{"error_type": type(exc).__name__}]})
            except Exception:
                pass
        print(json.dumps({"status": "blocked", "error_type": type(exc).__name__}), flush=True)
        return 2


if __name__ == "__main__":
    sys.exit(main())

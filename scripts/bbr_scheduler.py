"""Continuous BBR scheduler core: bounded admission, safe stop, idempotency.

It decides WHICH free agents may be launched in one pass and runs a bounded
loop of passes. It never launches anything by itself: the caller injects the
launch callable (which performs the real dispatch elsewhere), the state
reader, the stop check and the sleep, so every rule is testable without
timers, network or the Worker.

Limits: at most one execution per agent and five global executions at any
time (both overridable only downwards by the caller's policy).
"""
import json

INTERVAL_SECONDS = 15
MAX_PER_AGENT = 1
MAX_GLOBAL = 5
MAX_PASSES = 10000


def _int(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("Invalid scheduler integer")
    return value


def plan(state, *, max_per_agent=MAX_PER_AGENT, max_global=MAX_GLOBAL):
    """Admission for one pass.

    ``state`` maps an agent to ``{"running": int >= 0, "available": bool,
    "queue": [request_id, ...]}`` (queued ids in priority order). Returns
    ``{"launch": [{"agent", "request_id"}], "skipped": {agent: reason}}``
    in deterministic agent order, never exceeding the caps.
    """
    _int(max_per_agent, 1, MAX_PER_AGENT)
    _int(max_global, 1, MAX_GLOBAL)
    if not isinstance(state, dict):
        raise ValueError("Invalid scheduler state")
    running_total = 0
    for agent, entry in state.items():
        if not isinstance(agent, str) or not agent:
            raise ValueError("Invalid scheduler agent")
        if not isinstance(entry, dict) or set(entry) != {"running", "available", "queue"}:
            raise ValueError("Invalid scheduler entry")
        _int(entry["running"], 0, MAX_GLOBAL)
        if not isinstance(entry["available"], bool):
            raise ValueError("Invalid scheduler availability")
        queue = entry["queue"]
        if (not isinstance(queue, list) or len(queue) > MAX_PASSES
                or any(not isinstance(item, str) or not item for item in queue)
                or len(set(queue)) != len(queue)):
            raise ValueError("Invalid scheduler queue")
        running_total += entry["running"]
    budget = max(0, max_global - running_total)
    launch = []
    skipped = {}
    for agent in sorted(state):
        entry = state[agent]
        if budget <= 0:
            skipped[agent] = "global-limit"
        elif entry["running"] >= max_per_agent:
            skipped[agent] = "agent-limit"
        elif not entry["available"]:
            skipped[agent] = "unavailable"
        elif not entry["queue"]:
            skipped[agent] = "idle"
        else:
            launch.append({"agent": agent, "request_id": entry["queue"][0]})
            budget -= 1
    return {"launch": launch, "skipped": skipped}


def serve(root, *, state, launch, stop, passes, sleep,
          max_per_agent=MAX_PER_AGENT, max_global=MAX_GLOBAL,
          interval=INTERVAL_SECONDS, prepare=None, publish=None, record=None):
    """Run bounded passes of admission + launch.

    ``stop()`` is checked before every pass and before every launch (a stop
    takes effect immediately). ``state()`` is re-read every pass, so
    concurrency is dynamic. A request id launched once is never launched
    again in this run (idempotency); ``launch`` returns True when the launch
    was accepted.

    Optional per-pass hooks integrate the existing Worker stages without a
    second scheduler: ``prepare()`` runs before admission (remote discovery/
    import), ``publish(prepared)`` runs every pass independently of agent
    execution (reply review/publication; it receives the value returned by
    ``prepare``) and ``record(report)`` receives one bounded report per pass.
    A hook failure is isolated in that pass report; it never aborts the loop.

    Returns a bounded summary.
    """
    _int(passes, 1, MAX_PASSES)
    _int(interval, 1, 3600)
    for name, callable_value in (("state", state), ("launch", launch),
                                 ("stop", stop), ("sleep", sleep)):
        if not callable(callable_value):
            raise ValueError("Scheduler dependency must be callable: " + name)
    for name, callable_value in (("prepare", prepare), ("publish", publish),
                                 ("record", record)):
        if callable_value is not None and not callable(callable_value):
            raise ValueError("Scheduler hook must be callable: " + name)
    from concurrent.futures import ThreadPoolExecutor

    def guarded(item):
        try:
            return item, bool(launch(item["agent"], item["request_id"])), None
        except Exception as exc:  # one agent must never stop the others
            return item, False, type(exc).__name__

    launched = []
    errors = []
    stage_errors = []
    seen = set()
    in_flight = {}
    passes_run = 0
    stopped = False
    ever_active = set()
    active_max = 0

    def collect(future):
        item, accepted, error = future.result()
        in_flight.pop(future, None)
        if error is not None:
            errors.append({"agent": item["agent"],
                           "request_id": item["request_id"],
                           "error": error})
            return {"request": item["request_id"], "agent": item["agent"],
                    "error_type": error}
        if accepted:
            seen.add(item["request_id"])
            launched.append(dict(item))
            return {"request": item["request_id"], "agent": item["agent"],
                    "dispatch": "accepted"}
        return {"request": item["request_id"], "agent": item["agent"],
                "dispatch": "not-accepted"}

    # One persistent pool for the whole run: new requests are admitted while
    # previous executions are still alive (never a batch barrier).
    with ThreadPoolExecutor(max_workers=max_global) as pool:
        for index in range(passes):
            if stop():
                stopped = True
                break
            completed = []
            for future in list(in_flight):
                if future.done():
                    completed.append(collect(future))
            pass_errors = []
            prepared = None
            if prepare is not None:
                try:
                    prepared = prepare()
                except Exception as exc:  # discovery failure never aborts the loop
                    pass_errors.append({"stage": "prepare", "error": type(exc).__name__})
            current = state()
            admitted = plan(current, max_per_agent=max_per_agent, max_global=max_global)
            submitted = []
            for item in admitted["launch"]:
                if stop():
                    stopped = True
                    break
                request_id = item["request_id"]
                if request_id in seen or any(
                        pending["request_id"] == request_id for pending in in_flight.values()):
                    continue
                if len(in_flight) >= max_global:
                    break
                # Reserve the agent at submission, even before its thread starts.
                if any(pending["agent"] == item["agent"]
                       for pending in in_flight.values()):
                    continue
                in_flight[pool.submit(guarded, item)] = item
                submitted.append(dict(item))
            published = []
            if publish is not None:
                try:
                    outcome = publish(prepared)
                    if isinstance(outcome, dict) and isinstance(outcome.get("results"), list):
                        published = [entry for entry in outcome["results"]
                                     if isinstance(entry, dict)]
                except Exception as exc:  # publication is independent and isolated
                    pass_errors.append({"stage": "publish", "error": type(exc).__name__})
            passes_run += 1
            active = sorted({pending["agent"] for pending in in_flight.values()})
            ever_active.update(active)
            active_max = max(active_max, len(active))
            counters = {
                "pass": passes_run,
                "queued": sum(len(entry["queue"]) for entry in current.values()),
                "available": sum(1 for entry in current.values() if entry["available"]),
                "admitted": len(admitted["launch"]),
                "submitted": len(submitted),
                "completed": len(completed),
                "accepted": sum(1 for entry in completed
                                if entry.get("dispatch") == "accepted"),
                "active": len(active),
                "errors": len(pass_errors) + sum(1 for entry in completed
                                                if "error_type" in entry),
            }
            report = {
                "status": "stopped" if stopped else "pass-complete",
                "pass": passes_run,
                "scan": prepared if isinstance(prepared, dict) else {"results": []},
                "results": (completed + [
                    {"request": item["request_id"], "agent": item["agent"],
                     "dispatch": "submitted"} for item in submitted] + published)[:200],
                "launched": submitted[:200],
                "errors": (pass_errors + [entry for entry in completed
                                          if "error_type" in entry])[:200],
                "active": active[:20],
                "counters": counters,
            }
            if record is not None:
                try:
                    record(report)
                except Exception as exc:  # a failed snapshot never aborts the loop
                    pass_errors.append({"stage": "record", "error": type(exc).__name__})
            stage_errors.extend(pass_errors)
            if stopped or index + 1 == passes:
                break
            sleep(interval)
        completed = []
        for future in list(in_flight):
            completed.append(collect(future))
        # Flush final replies after normal bounded drain, never on explicit stop.
        if not stopped and not stop():
            try:
                prepared = prepare() if prepare is not None else None
                outcome = publish(prepared) if publish is not None else None
                published = outcome.get("results", []) if isinstance(outcome, dict) else []
                if record is not None:
                    record({"status": "drained", "scan": prepared or {"results": []},
                            "results": (completed + published)[:200]})
            except Exception as exc:
                stage_errors.append({"stage": "drain", "error": type(exc).__name__})
    return {"status": "stopped" if stopped else "bounded",
            "passes": passes_run, "launched": launched,
            "launched_count": len(launched), "errors": errors,
            "active": sorted(ever_active), "active_count": len(ever_active),
            "counters": {"passes": passes_run, "launched": len(launched),
                         "errors": len(errors), "active_max": active_max},
            "stage_errors": stage_errors[:200]}


def load_session_routes(root):
    """Read ``bbr-sessions.json`` as agent -> (session, model), fail-closed.

    Same custody rules as the Worker: exact agent keys, unique JSON keys and
    a two-string route per agent. The file is never created here.
    """
    from pathlib import Path
    import bbr
    import bbr_opencode

    path = Path(root) / "bbr-sessions.json"
    if not path.is_file():
        raise ValueError("Session routes file is missing")
    routes = json.loads(path.read_text(encoding="utf-8"),
                        object_pairs_hook=bbr_opencode.bbr_unique)
    if not isinstance(routes, dict) or not routes or not set(routes) <= set(bbr.REMOTE_AGENTS):
        raise ValueError("Invalid session routes")
    out = {}
    for agent, route in routes.items():
        # Installed format: agent -> {"session": ..., "model": ...}.
        if (not isinstance(route, dict) or set(route) != {"session", "model"}
                or any(not isinstance(value, str) or not value or len(value) > 200
                       for value in route.values())):
            raise ValueError("Invalid session route")
        out[agent] = (route["session"], route["model"])
    return out


def worker_launcher(root, *, cli, session_routes, dispatch=None):
    """Per-request dispatch adapter resolving the route of EACH agent.

    ``session_routes`` is a mapping agent -> (session, model) or a callable.
    It uses ``bbr_opencode.dispatch`` (one request, one agent), so the batch
    barrier no longer applies. It never publishes by itself (export stays
    independent) and never replaces the installed Worker.
    """
    if dispatch is None:
        import bbr_opencode
        dispatch = bbr_opencode.dispatch

    def route_for(agent):
        route = session_routes(agent) if callable(session_routes) else session_routes.get(agent)
        if (not isinstance(route, (list, tuple)) or len(route) != 2
                or any(not isinstance(value, str) or not value for value in route)):
            raise ValueError("No valid session route for the agent")
        return route[0], route[1]

    def launch(agent, request_id):
        session, model = route_for(agent)
        result = dispatch(root, request_id, cli=cli, session=session,
                          model=model, apply=True, agent=agent)
        if not isinstance(result, dict) or not isinstance(result.get("status"), str):
            raise ValueError("Unexpected dispatch result")
        return result["status"] == "process-exited"

    return launch


def worker_state(root, *, running=None, in_flight=None):
    """Per-agent scheduler state from the real BAB mailboxes.

    ``queue`` holds the pending (unacked) A0 request ids per agent, in
    deterministic order, excluding requests that already have a dispatch
    intent (``bbr-dispatch/<request_id>.json``) or that are in flight (the
    caller passes their ids). ``running`` defaults to zero because a
    synchronous worker cannot have two executions in flight in the same
    process, and an operator may pass known in-flight counts. Unreadable
    mailboxes are reported as unavailable instead of silently empty.
    """
    import bab
    import bbr
    from pathlib import Path

    if running is None:
        running = {}
    if not isinstance(running, dict) or any(
            not isinstance(agent, str) or type(count) is not int or count < 0
            for agent, count in running.items()):
        raise ValueError("Invalid running map")
    if in_flight is None:
        in_flight = ()
    if (not isinstance(in_flight, (set, frozenset, list, tuple))
            or any(not isinstance(item, str) or not item for item in in_flight)):
        raise ValueError("Invalid in-flight set")
    in_flight = set(in_flight)
    dispatch_dir = Path(root) / "bbr-dispatch"
    state = {}
    for agent in sorted(bbr.REMOTE_AGENTS):
        try:
            rows = bab.read_inbox(root, agent, include_acked=False)
        except (OSError, ValueError):
            state[agent] = {"running": 0, "available": False, "queue": []}
            continue
        messages = rows[0] if isinstance(rows, tuple) and rows else rows
        queue = sorted(
            message["id"] for message in messages
            if isinstance(message, dict) and message.get("type") == "request"
            and message.get("sender") == "A0" and isinstance(message.get("id"), str)
            and message["id"] not in in_flight
            and not (dispatch_dir / (message["id"] + ".json")).is_file())
        state[agent] = {"running": running.get(agent, 0), "available": True, "queue": queue}
    return state


def serve_worker(root, *, launcher, stop, passes, sleep,
                 running=None, max_per_agent=MAX_PER_AGENT,
                 max_global=MAX_GLOBAL, interval=INTERVAL_SECONDS,
                 prepare=None, publish=None, record=None):
    """Continuous dispatch over the real bus with an injected launcher.

    ``launcher(agent, request_id) -> bool`` performs the actual dispatch
    (e.g. the BBR worker cycle) elsewhere; this function only decides and
    enforces caps, safe stop and idempotency. Requests already dispatched or
    in flight are excluded from the queue, and in-flight executions count as
    running, so the same agent is never admitted twice. Export/publish
    independence is preserved because launches never publish and ``publish``
    runs on its own every pass (see ``serve``).
    """
    import threading

    lock = threading.Lock()
    in_flight = {}

    def tracked_launch(agent, request_id):
        with lock:
            in_flight[request_id] = agent
        try:
            return launcher(agent, request_id)
        finally:
            with lock:
                in_flight.pop(request_id, None)

    def current_state():
        with lock:
            pending = dict(in_flight)
        base = running() if callable(running) else running
        if base is None:
            base = {}
        if not isinstance(base, dict):
            raise ValueError("Invalid running map")
        counts = dict(base)
        for agent in pending.values():
            counts[agent] = counts.get(agent, 0) + 1
        return worker_state(root, running=counts, in_flight=set(pending))

    return serve(
        root,
        state=current_state,
        launch=tracked_launch, stop=stop, passes=passes, sleep=sleep,
        max_per_agent=max_per_agent, max_global=max_global, interval=interval,
        prepare=prepare, publish=publish, record=record)


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    args = parser.parse_args()
    stop_path = args.root + "/bbr.stop"
    import os
    print(json.dumps({"stop": os.path.exists(stop_path),
                      "interval_seconds": INTERVAL_SECONDS,
                      "max_per_agent": MAX_PER_AGENT,
                      "max_global": MAX_GLOBAL}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

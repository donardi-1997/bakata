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
          interval=INTERVAL_SECONDS):
    """Run bounded passes of admission + launch.

    ``stop()`` is checked before every pass and before every launch (a stop
    takes effect immediately). ``state()`` is re-read every pass, so
    concurrency is dynamic. A request id launched once is never launched
    again in this run (idempotency); ``launch`` returns True when the launch
    was accepted. Returns a bounded summary.
    """
    _int(passes, 1, MAX_PASSES)
    _int(interval, 1, 3600)
    for name, callable_value in (("state", state), ("launch", launch),
                                 ("stop", stop), ("sleep", sleep)):
        if not callable(callable_value):
            raise ValueError("Scheduler dependency must be callable: " + name)
    launched = []
    seen = set()
    passes_run = 0
    stopped = False
    for index in range(passes):
        if stop():
            stopped = True
            break
        current = state()
        admitted = plan(current, max_per_agent=max_per_agent, max_global=max_global)
        for item in admitted["launch"]:
            if stop():
                stopped = True
                break
            if item["request_id"] in seen:
                continue
            if launch(item["agent"], item["request_id"]):
                seen.add(item["request_id"])
                launched.append(dict(item))
        passes_run += 1
        if stopped or index + 1 == passes:
            break
        sleep(interval)
    return {"status": "stopped" if stopped else "bounded",
            "passes": passes_run, "launched": launched,
            "launched_count": len(launched)}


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

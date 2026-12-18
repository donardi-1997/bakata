"""Integral continuous-mode test of the real ``bbr_worker.main()`` entrypoint.

A real temporary BAB bus carries the requests and the reply. The
remote-facing boundaries are replaced with ``unittest.mock.patch``: discovery
(scripted to return no imported items), the agent CLI
(``bbr_opencode.dispatch``) and the GitHub transport (a fake ``get``/``post``
injected into the real publication code). Reply custody therefore travels the
real receipt + dispatch-intent path, and publication runs the real review,
intent, comment validation and receipt code. The pass timer is recorded
instead of sleeping for the interval, and the Windows ACL preflight is
stubbed exactly as the other offline BBR suites do.

``--publish-structured`` is included on purpose: in continuous mode applied
publication is opt-in (the review gate in ``bbr_worker.py:118-120`` and the
``PublishStructured`` switch in ``bbr_schedule.ps1:44``), and the narrative
v1 report is the structured format. Without that switch the reply is only
reviewed and a remote comment is never posted.
"""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import bab  # noqa: E402
import bbr  # noqa: E402
import bbr_discover  # noqa: E402
import bbr_github  # noqa: E402
import bbr_identity  # noqa: E402
import bbr_opencode  # noqa: E402
import bbr_publish  # noqa: E402
import bbr_report_v1  # noqa: E402
import bbr_worker  # noqa: E402


def stamp(value):
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


@unittest.skipUnless(sys.platform == "win32", "continuous worker requires native Windows")
class ContinuousWorkerIntegrationTests(unittest.TestCase):
    CYCLES = 2
    INTERVAL = 30
    REPOSITORY = "example/bus"
    REPOSITORY_ID = 123
    AUTHOR_ID = 456
    PUBLISHER_ID = 789
    ISSUE = 1
    # UUIDs with hex letters in every group: the export text filter rejects
    # all-digit UUIDs as phone-like, so these keep the fixture deterministic.
    REQ_A2 = "a2b4c6d8-1e3f-4a5b-8c7d-9e0f1a2b3c4d"
    REQ_A4 = "b3c5d7e9-2f4a-4b6c-9d8e-0f1a2b3c4d5e"
    REQ_A5 = "c4d6e8f0-3a5b-4c7d-8e9f-1a2b3c4d5e6f"
    REQ_REPLY = "d5e7f901-4b6c-4d8e-9f0a-2b3c4d5e6f70"
    REPLY_ID = "e6f80123-5c7d-4e9f-8a1b-3c4d5e6f7081"
    SESSIONS = {
        "A2": ("ses-a2", "m-free"),
        "A4": ("ses-a4", "m-free"),
        "A5": ("ses-a5", "m-free"),
    }
    DISPATCH_REQUESTS = {"A2": REQ_A2, "A4": REQ_A4, "A5": REQ_A5}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        bab.init_bus(self.root, agents=["A0", "A2", "A4", "A5"])
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.policy = {"repository": self.REPOSITORY,
                       "repository_id": self.REPOSITORY_ID,
                       "author_id": self.AUTHOR_ID,
                       "publisher_id": self.PUBLISHER_ID}
        (self.root / "bbr-policy.json").write_text(
            json.dumps(self.policy), encoding="utf-8")
        (self.root / "bbr-sessions.json").write_text(json.dumps(
            {agent: {"session": session, "model": model}
             for agent, (session, model) in self.SESSIONS.items()}), encoding="utf-8")
        self._build_remote_fixture()
        self._build_report()
        self._seed_bus()

    # -- fixtures ---------------------------------------------------------
    def _build_remote_fixture(self):
        envelope_created = self.now - timedelta(minutes=20)
        self.envelope = {
            "schema": bbr.SCHEMA, "id": self.REQ_REPLY,
            "correlation_id": "f7a90234-6d8e-4fa1-9b2c-4d5e6f708192",
            "sender": "A0", "recipient": "A2", "type": "request",
            "subject": "Synthetic continuous request",
            "content": "Synthetic continuous request content",
            "created_at": stamp(envelope_created),
            "expires_at": stamp(envelope_created + timedelta(hours=1)),
        }
        self.raw_envelope = json.dumps(self.envelope).encode("utf-8")
        issue_created = envelope_created + timedelta(seconds=60)
        self.repo = {"id": self.REPOSITORY_ID, "private": True,
                     "full_name": self.REPOSITORY}
        self.issue = {
            "number": self.ISSUE, "state": "open",
            "user": {"id": self.AUTHOR_ID, "type": "User"},
            "repository_url": "https://api.github.com/repos/" + self.REPOSITORY,
            "created_at": stamp(issue_created),
            "updated_at": stamp(issue_created),
            "body": self.raw_envelope.decode("utf-8"),
        }
        self.transport = {"repository_id": self.REPOSITORY_ID,
                          "issue_number": self.ISSUE,
                          "author_id": self.AUTHOR_ID}
        self.get_calls = []
        self.posts = []

    def _build_report(self):
        markdown = "\n".join([
            "# Continuous worker integration report",
            "",
            "## Context",
            "A bounded continuous pass was exercised over a temporary BAB bus.",
            "Remote transport and the agent CLI were simulated; the bus, the",
            "custody records, scheduler admission and publication review stayed real.",
            "",
            "## Observations",
            "- Discovery ran once per pass and returned no imported items.",
            "- A4 stayed in flight while A2 and A5 completed their dispatches.",
            "- Each dispatch resolved the session and model of its own agent.",
            "- The pending reply was exported as a structured narrative report.",
            "",
            "## Decisions",
            "- Keep the worker bounded: two passes, explicit interval, safe stop.",
            "- Publish only the reviewed structured report of the pending reply.",
            "- Never share one session or model across different agents.",
            "",
            "## Blockers",
            "- None observed in this synthetic run.",
            "",
            "## Next steps",
            "- Repeat with several correlated replies and a stop request.",
            "- Exercise an expired request whose reply is still owed.",
            "",
            "## Questions to A0",
            "- Should continuous publication remain opt-in by switch?",
            "",
            "## Evidence",
            "The local bus, receipts, export intent and comment validation were real.",
        ])
        data = {
            "schema": bbr_report_v1.SCHEMA,
            "version": bbr_report_v1.VERSION,
            "request_id": self.REQ_REPLY,
            "agent": "A2",
            "generated_at": stamp(self.now - timedelta(minutes=1)),
            "status": "final",
            "summary": "Two continuous passes dispatched three agents and published one reply.",
            "sections": {
                "progress": ["Continuous passes executed with per-agent dispatch."],
                "decisions": ["Publication stayed opt-in through the structured switch."],
                "blockers": [],
                "next_steps": ["Cover a stop request between passes."],
                "questions_to_a0": ["Confirm the continuous publication policy."],
                "evidence": [{"ref": "bbr_worker.py:continuous", "sha256": None}],
            },
            "markdown": markdown,
            "commercial_authorized": False,
        }
        self.report = bbr_report_v1.report(data, now=self.now)

    def _seed_bus(self):
        # Real import custody for the request whose reply is pending.
        bbr.import_envelope(self.raw_envelope, root=self.root, now=self.now,
                            apply=True, transport=self.transport)
        # A prior dispatch attempt already owns this request: it must not be
        # dispatched again, and its reply still has custody.
        bab.publish_json(
            self.root / "bbr-dispatch" / (self.REQ_REPLY + ".json"),
            {"id": self.REQ_REPLY, "session": "ses-a2", "model": "m-free"})
        request = bab.find_message(self.root, "A2", self.REQ_REPLY)
        self.reply, _ = bab.send_message(
            self.root, "A2", "A0", "response", "Continuous narrative report",
            json.dumps(self.report, sort_keys=True),
            references=[self.REQ_REPLY],
            correlation_id=request["correlation_id"],
            message_id=self.REPLY_ID)
        for agent, request_id in self.DISPATCH_REQUESTS.items():
            bab.send_message(self.root, "A0", agent, "request",
                             "Synthetic work for " + agent,
                             "Synthetic work for " + agent,
                             message_id=request_id)

    # -- test -------------------------------------------------------------
    def test_continuous_entrypoint_dispatches_per_agent_and_publishes(self):
        lock = threading.Lock()
        dispatch_calls = []
        a4_started = threading.Event()
        a4_release = threading.Event()
        a2_done = threading.Event()
        a5_done = threading.Event()
        a4_blocked_when = {}
        a4_wait = {}
        a4_release_after_others = {}
        discover_calls = []
        sleeps = []

        def fake_discover(root, *, apply=False):
            discover_calls.append((root, apply))
            return {"status": "scan-complete", "results": []}

        def fake_dispatch(root, request_id, *, cli, session, model,
                          apply=False, agent="A2"):
            if agent == "A4":
                a4_started.set()
                a4_wait["released"] = a4_release.wait(30)
            elif not a4_started.wait(10):
                raise AssertionError("A4 never started")
            with lock:
                dispatch_calls.append({"agent": agent, "request": request_id,
                                       "session": session, "model": model,
                                       "cli": cli, "apply": apply})
                if agent in ("A2", "A5"):
                    a4_blocked_when[agent] = (a4_started.is_set()
                                              and not a4_release.is_set())
            if agent == "A2":
                a2_done.set()
            elif agent == "A5":
                a5_done.set()
            return {"status": "process-exited"}

        def release_after_others():
            both = a2_done.wait(10) and a5_done.wait(10)
            a4_release_after_others["value"] = both
            a4_release.set()

        def fake_get(endpoint):
            self.get_calls.append(endpoint)
            if endpoint == "repos/" + self.REPOSITORY:
                return self.repo
            if endpoint == "repos/" + self.REPOSITORY + "/issues/" + str(self.ISSUE):
                return self.issue
            raise AssertionError("unexpected remote endpoint: " + endpoint)

        def fake_post(endpoint, body):
            self.posts.append((endpoint, body))
            current = stamp(datetime.now(timezone.utc))
            return {"id": 9001, "body": body,
                    "user": {"id": self.PUBLISHER_ID, "type": "User"},
                    "created_at": current, "updated_at": current,
                    "issue_url": "https://api.github.com/repos/"
                                 + self.REPOSITORY + "/issues/" + str(self.ISSUE)}

        # The publication defaults bind the real transport at import time, so
        # the real publish is wrapped only to inject the simulated get/post.
        real_publish = bbr_publish.publish

        def transport_publish(root, **options):
            options["get"] = fake_get
            options["post"] = fake_post
            return real_publish(root, **options)

        def fake_sleep(seconds):
            sleeps.append(seconds)

        releaser = threading.Thread(target=release_after_others,
                                    name="a4-releaser", daemon=True)
        self.addCleanup(a4_release.set)
        releaser.start()
        output = io.StringIO()
        argv = ["bbr_worker.py", "--root", str(self.root), "--cli", "cli",
                "--apply-import", "--enable-dispatch", "--continuous",
                "--cycles", str(self.CYCLES), "--interval", str(self.INTERVAL),
                "--publish-structured"]
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(bbr_discover, "discover",
                                             side_effect=fake_discover))
            stack.enter_context(patch.object(bbr_opencode, "dispatch",
                                             side_effect=fake_dispatch))
            stack.enter_context(patch.object(bbr_github, "_get", new=fake_get))
            stack.enter_context(patch.object(bbr_publish, "publish",
                                             new=transport_publish))
            stack.enter_context(patch.object(bbr_worker.time, "sleep",
                                             side_effect=fake_sleep))
            stack.enter_context(patch.object(sys, "argv", argv))
            if sys.platform == "win32":
                # Platform ACL probe only; policy loading stays real.
                stack.enter_context(patch.object(bbr_identity, "verify_windows_acl",
                                                 return_value=None))
            # Any surviving real transport call is a failure, never network.
            guard = stack.enter_context(patch.object(
                subprocess, "run",
                side_effect=AssertionError("real subprocess transport escaped")))
            with contextlib.redirect_stdout(output):
                code = bbr_worker.main()

        releaser.join(15)
        self.assertFalse(releaser.is_alive())

        # 1. Real entrypoint contract.
        self.assertEqual(code, 0)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["status"], "bounded")
        self.assertEqual(payload["passes"], self.CYCLES)
        self.assertEqual(payload["launched_count"], len(self.DISPATCH_REQUESTS))
        self.assertEqual(payload["active"], ["A2", "A4", "A5"])
        self.assertEqual(payload["errors"], [])

        # 2. Discovery once per pass.
        self.assertEqual(len(discover_calls), self.CYCLES)
        self.assertTrue(all(apply for _root, apply in discover_calls))
        self.assertEqual(sleeps, [self.INTERVAL] * (self.CYCLES - 1))

        # 3. Per-agent routes while A4 stayed blocked.
        with lock:
            calls = list(dispatch_calls)
        by_agent = {call["agent"]: call for call in calls}
        self.assertEqual(sorted(by_agent), ["A2", "A4", "A5"])
        for agent, (session, model) in self.SESSIONS.items():
            with self.subTest(agent=agent):
                call = by_agent[agent]
                self.assertEqual(call["request"], self.DISPATCH_REQUESTS[agent])
                self.assertEqual((call["session"], call["model"]),
                                 (session, model))
                self.assertEqual(call["cli"], "cli")
                self.assertTrue(call["apply"])
        self.assertEqual(set(a4_blocked_when), {"A2", "A5"})
        self.assertTrue(all(a4_blocked_when.values()))
        self.assertTrue(a4_started.is_set())
        self.assertTrue(a4_wait.get("released"))
        self.assertTrue(a4_release_after_others.get("value"))

        # 4. Remote publication of the extensive reply and last-pass record.
        self.assertEqual(len(self.posts), 1)
        endpoint, body = self.posts[0]
        self.assertEqual(endpoint, "repos/" + self.REPOSITORY
                         + "/issues/" + str(self.ISSUE) + "/comments")
        self.assertIn(self.report["report_sha256"], body)
        snapshot = json.loads(
            (self.root / "bbr-worker-last.json").read_text(encoding="utf-8"))
        self.assertEqual(snapshot["pass"], self.CYCLES)
        self.assertEqual(snapshot["status"], "pass-complete")
        self.assertTrue(any(entry.get("reply") == self.REPLY_ID
                            for entry in snapshot["results"]))

        # 5. No real network/subprocess and no stray dispatch.
        self.assertEqual(guard.call_count, 0)
        self.assertEqual(self.get_calls,
                         ["repos/" + self.REPOSITORY,
                          "repos/" + self.REPOSITORY + "/issues/" + str(self.ISSUE)])
        intents = sorted(path.name for path in
                         (self.root / "bbr-dispatch").glob("*.json"))
        self.assertEqual(intents, [self.REQ_REPLY + ".json"])
        a0_messages, invalid = bab.read_inbox(self.root, "A0", include_acked=True)
        self.assertEqual(invalid, [])
        self.assertFalse({message["id"] for message in a0_messages}
                         & {Path(name).stem for name in intents})
        self.assertFalse(any(call["agent"] == "A0" for call in calls))
        self.assertEqual(len(calls), len(self.DISPATCH_REQUESTS))


if __name__ == "__main__":
    unittest.main()

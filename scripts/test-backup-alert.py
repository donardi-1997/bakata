#!/usr/bin/env python3
"""Offline contract tests for the SNS backup failure notifier."""
import contextlib
import io
import importlib.util
import os
import sys
import types
from pathlib import Path

MODULE_PATH = Path(__file__).with_name("notify-backup-failure.py")
TOPIC = "arn:aws:sns:us-east-1:765761474007:bakata-dev-backup-alerts"


class FakeClient:
    def __init__(self, service, identity, response, calls):
        self.service = service
        self.identity = identity
        self.response = response
        self.calls = calls

    def get_caller_identity(self):
        self.calls.append(("identity", self.service))
        return {"Arn": self.identity}

    def publish(self, **kwargs):
        self.calls.append(("publish", kwargs))
        return self.response


def load_with_fake(identity, response, calls):
    fake_boto3 = types.ModuleType("boto3")

    class FakeSession:
        def __init__(self, region_name):
            assert region_name == "us-east-1"

        def client(self, service):
            return FakeClient(service, identity, response, calls)

    fake_boto3.Session = FakeSession
    sys.modules["boto3"] = fake_boto3
    spec = importlib.util.spec_from_file_location("backup_alert", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    old_topic = os.environ.get("BAKATA_BACKUP_ALERT_TOPIC_ARN")
    os.environ["BAKATA_BACKUP_ALERT_TOPIC_ARN"] = TOPIC
    calls = []
    notifier = load_with_fake(
        "arn:aws:sts::765761474007:assumed-role/BakataDevSSMRole/test",
        {"MessageId": "mock-message-id"},
        calls,
    )
    with contextlib.redirect_stdout(io.StringIO()):
        notifier.main()
    publish = next(args for kind, args in calls if kind == "publish")
    assert publish["TopicArn"] == TOPIC
    assert publish["Subject"] == "Bakatá dev backup failed"
    assert "backup contents" in publish["Message"]
    assert not any(secret in publish["Message"] for secret in ("password", "token", "database.sql"))

    os.environ["BAKATA_BACKUP_ALERT_TOPIC_ARN"] = "arn:aws:sns:us-east-1:765761474007:other"
    try:
        notifier.main()
    except RuntimeError:
        pass
    else:
        raise AssertionError("Unapproved topic must fail closed")

    os.environ["BAKATA_BACKUP_ALERT_TOPIC_ARN"] = TOPIC
    wrong_identity = load_with_fake("arn:aws:iam::765761474007:user/untrusted", {}, [])
    try:
        wrong_identity.main()
    except RuntimeError:
        pass
    else:
        raise AssertionError("Unexpected AWS principal must fail closed")

    if old_topic is None:
        os.environ.pop("BAKATA_BACKUP_ALERT_TOPIC_ARN", None)
    else:
        os.environ["BAKATA_BACKUP_ALERT_TOPIC_ARN"] = old_topic
    print("Backup SNS alert contract: PASS (mock only; no AWS publish)")


if __name__ == "__main__":
    main()

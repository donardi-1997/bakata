#!/usr/bin/env python3
"""Publish a minimal development-backup failure alert to the approved SNS topic."""
import datetime
import os
import socket
import sys

import boto3

REGION = "us-east-1"
TOPIC_ARN = "arn:aws:sns:us-east-1:765761474007:bakata-dev-backup-alerts"


def main():
    if os.environ.get("BAKATA_BACKUP_ALERT_TOPIC_ARN") != TOPIC_ARN:
        raise RuntimeError("Backup alert topic is unset or does not match the approved dev topic")

    session = boto3.Session(region_name=REGION)
    identity = session.client("sts").get_caller_identity()
    if ":assumed-role/BakataDevSSMRole/" not in identity.get("Arn", ""):
        raise RuntimeError("Unexpected AWS identity for backup alert")

    timestamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
    message = (
        "Bakatá development backup failed. "
        f"Host: {socket.gethostname()}. "
        f"Time (UTC): {timestamp}. "
        "Inspect the restricted system journal; no backup contents are included."
    )
    response = session.client("sns").publish(
        TopicArn=TOPIC_ARN,
        Subject="Bakatá dev backup failed",
        Message=message,
    )
    if not response.get("MessageId"):
        raise RuntimeError("SNS did not return a message ID")
    print("Backup failure alert accepted by SNS.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Backup alert failed: {exc}", file=sys.stderr)
        raise

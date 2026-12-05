"""Privacy-minimized DynamoDB run memory with idempotent keys and TTL."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from decimal import Decimal

TENANT_PK = "BAKATA#QA"
RETENTION_DAYS = 30
MAX_MEMORY_BYTES = 300_000
GLOBAL_LEASE_SECONDS = 1800
RUN_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")


class DynamoRunMemory:
    """Store reports, agent checkpoints and token totals, never prompts/secrets."""

    def __init__(self, table, *, clock=None):
        self.table = table
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.claim_failure_reason = None

    def _now(self):
        value = self.clock()
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("Memory clock must be UTC.")
        return value.astimezone(timezone.utc)

    @staticmethod
    def _usage_count(value) -> int:
        if type(value) is int and value >= 0:
            return value
        if isinstance(value, Decimal) and value >= 0 and value == value.to_integral_value():
            return int(value)
        return 0

    def claim(self, run_id: str) -> bool:
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            raise ValueError("Invalid BBA run ID.")
        now = self._now()
        try:
            self.table.put_item(
                Item={
                    "pk": TENANT_PK,
                    "sk": "LOCK#GLOBAL",
                    "run_id": run_id,
                    "status": "running",
                    "created_at": now.isoformat(),
                    "expires_at": int((now + timedelta(seconds=GLOBAL_LEASE_SECONDS)).timestamp()),
                },
                ConditionExpression="attribute_not_exists(pk) OR expires_at < :now",
                ExpressionAttributeValues={":now": int(now.timestamp())},
            )
        except Exception as exc:
            if getattr(exc, "response", {}).get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                self.claim_failure_reason = "another-bba-run-is-active"
                return False
            raise
        try:
            self.table.put_item(
                Item={
                    "pk": TENANT_PK,
                    "sk": "LOCK#" + run_id,
                    "run_id": run_id,
                    "status": "running",
                    "created_at": now.isoformat(),
                    # Keep the idempotency claim for the same retention window
                    # as run evidence; a retry with a reused run_id must not
                    # buy a second set of model calls after one day.
                    "expires_at": int((now + timedelta(days=RETENTION_DAYS)).timestamp()),
                },
                ConditionExpression="attribute_not_exists(pk) AND attribute_not_exists(sk)",
            )
        except Exception as exc:
            if getattr(exc, "response", {}).get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                self._release_global(run_id, now, "duplicate-run")
                self.claim_failure_reason = "duplicate-run-id"
                return False
            try:
                self._release_global(run_id, now, "run-claim-failed")
            except Exception:
                # A failed release is bounded by the global lease expiration.
                pass
            raise
        self.claim_failure_reason = None
        return True

    def _release_global(self, run_id: str, now: datetime, status: str) -> None:
        self.table.update_item(
            Key={"pk": TENANT_PK, "sk": "LOCK#GLOBAL"},
            UpdateExpression="SET #s = :status, expires_at = :expires, finished_at = :finished",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":status": status,
                ":expires": int(now.timestamp()) - 1,
                ":finished": now.isoformat(),
                ":run_id": run_id,
            },
            ConditionExpression="run_id = :run_id",
        )

    def checkpoint(self, run_id: str, agent_id: str, report: dict, usage: dict) -> None:
        if not RUN_ID.fullmatch(run_id) or not re.fullmatch(r"[a-z_]{1,40}", agent_id):
            raise ValueError("Invalid BBA checkpoint identity.")
        # Do not persist input prompts, tool payloads, raw evidence or AWS secrets.
        projection = {
            "agent_id": agent_id,
            "status": report.get("status"),
            "summary": report.get("summary", "")[:800],
            "evidence_refs": report.get("evidence_refs", [])[:20],
            "unknowns": report.get("unknowns", [])[:20],
            "model_id": usage.get("model_id"),
            "input_tokens": usage.get("input_tokens", 0),
            "output_tokens": usage.get("output_tokens", 0),
            "tool_call_count": usage.get("tool_call_count", 0),
        }
        encoded = json.dumps(projection, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > 16_000:
            raise ValueError("Agent checkpoint exceeds storage limit.")
        now = self._now()
        self.table.put_item(
            Item={
                "pk": TENANT_PK,
                "sk": "AGENT#" + run_id + "#" + agent_id,
                "run_id": run_id,
                "kind": "agent-checkpoint",
                "payload": encoded,
                "created_at": now.isoformat(),
                "expires_at": int((now + timedelta(days=RETENTION_DAYS)).timestamp()),
            },
            ConditionExpression="attribute_not_exists(pk) AND attribute_not_exists(sk)",
        )

    def recent(self, *, limit: int = 5) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError("Invalid BBA memory page size.")
        response = self.table.query(
            KeyConditionExpression="pk = :pk AND begins_with(sk, :prefix)",
            ExpressionAttributeValues={":pk": TENANT_PK, ":prefix": "RUN#"},
            ScanIndexForward=False,
            Limit=limit,
            ProjectionExpression="#run_id, #status, #summary, #digest, #usage, #created",
            ExpressionAttributeNames={
                "#run_id": "run_id",
                "#status": "status",
                "#summary": "summary",
                "#digest": "input_digest",
                "#usage": "usage",
                "#created": "created_at",
            },
        )
        memories = []
        for item in response.get("Items", []):
            stored_usage = item.get("usage", {})
            usage = {
                key: self._usage_count(stored_usage.get(key))
                for key in (
                    "agent_count", "request_count", "tool_call_count",
                    "input_tokens", "output_tokens", "total_tokens",
                )
            }
            memories.append({
                "run_id": item["run_id"],
                "status": item["status"],
                "summary": item.get("summary", "")[:500],
                "input_digest": item["input_digest"],
                "usage": usage,
                "created_at": item["created_at"],
            })
        return memories

    def finish(self, result: dict) -> None:
        run_id = result.get("run_id")
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            raise ValueError("Invalid BBA result identity.")
        report_rows = result.get("reports", [])
        report_projection = [{
            "agent_id": row.get("agent_id"),
            "status": row.get("status"),
            "summary": row.get("summary", "")[:500],
            "evidence_refs": row.get("evidence_refs", [])[:12],
            "unknowns": row.get("unknowns", [])[:12],
        } for row in report_rows[:12]]
        summary = "; ".join(
            row["agent_id"] + ":" + row["status"] for row in report_projection
        )[:1000]
        safe_usage = {
            key: result.get("usage", {}).get(key, 0)
            for key in (
                "agent_count", "request_count", "tool_call_count",
                "input_tokens", "output_tokens", "total_tokens",
            )
        }
        payload = {
            "schema": "bakata-bba-memory-v1",
            "run_id": run_id,
            "input_digest": result.get("input_digest"),
            "status": result.get("status"),
            "reports": report_projection,
            "usage": safe_usage,
            "human_approval_required": True,
            "actions_taken": [],
        }
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > MAX_MEMORY_BYTES:
            raise ValueError("Run memory exceeds storage limit.")
        now = self._now()
        sort_key = "RUN#" + now.strftime("%Y%m%dT%H%M%S.%fZ") + "#" + run_id
        self.table.put_item(
            Item={
                "pk": TENANT_PK,
                "sk": sort_key,
                "run_id": run_id,
                "kind": "run-memory",
                "status": result.get("status"),
                "summary": summary,
                "input_digest": result.get("input_digest", ""),
                "usage": safe_usage,
                "payload": encoded,
                "created_at": now.isoformat(),
                "expires_at": int((now + timedelta(days=RETENTION_DAYS)).timestamp()),
            },
            ConditionExpression="attribute_not_exists(pk) AND attribute_not_exists(sk)",
        )
        self.table.update_item(
            Key={"pk": TENANT_PK, "sk": "LOCK#" + run_id},
            UpdateExpression="SET #s = :status, finished_at = :finished",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":status": result.get("status", "unknown"),
                ":finished": now.isoformat(),
            },
            ConditionExpression="attribute_exists(pk) AND attribute_exists(sk)",
        )
        self._release_global(run_id, now, result.get("status", "completed"))

    @staticmethod
    def digest(value: bytes) -> str:
        return hashlib.sha256(value).hexdigest()

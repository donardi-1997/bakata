"""Privacy-minimized DynamoDB run memory with idempotent keys and TTL."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from decimal import Decimal

from .agent_catalog import AGENT_BY_ID

TENANT_PK = "BAKATA#QA"
RETENTION_DAYS = 30
MAX_MEMORY_BYTES = 300_000
GLOBAL_LEASE_SECONDS = 1800
RUN_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
INPUT_DIGEST = re.compile(r"\A[0-9a-f]{64}\Z")
AGENT_ID = re.compile(r"\A[a-z_]{1,40}\Z")
MAX_CHECKPOINTS_PER_RUN = 12
MAX_RUN_ATTEMPTS = 3


class DynamoRunMemory:
    """Store reports, agent checkpoints and token totals, never prompts/secrets."""

    def __init__(self, table, *, clock=None):
        self.table = table
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.claim_failure_reason = None
        self.resumed = False
        self.recovery_uncertain_agent = None
        self.attempt_number = 0
        self.input_digest = None
        self.run_sort_key = None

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

    @staticmethod
    def _integer(value) -> int | None:
        if type(value) is int and value >= 0:
            return value
        if isinstance(value, Decimal) and value >= 0 and value == value.to_integral_value():
            return int(value)
        return None

    def _query_one(self, sort_key: str) -> dict | None:
        response = self.table.query(
            KeyConditionExpression="pk = :pk AND sk = :sk",
            ExpressionAttributeValues={":pk": TENANT_PK, ":sk": sort_key},
            ConsistentRead=True,
            Limit=1,
        )
        rows = response.get("Items", [])
        return rows[0] if rows else None

    def claim(self, run_id: str, input_digest: str | None = None) -> bool:
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            raise ValueError("Invalid BBA run ID.")
        if input_digest is not None and (
            not isinstance(input_digest, str) or not INPUT_DIGEST.fullmatch(input_digest)
        ):
            raise ValueError("Invalid BBA input digest.")
        now = self._now()
        now_epoch = int(now.timestamp())
        self.input_digest = None
        self.resumed = False
        self.recovery_uncertain_agent = None
        self.attempt_number = 0
        self.run_sort_key = None
        try:
            self.table.put_item(
                Item={
                    "pk": TENANT_PK,
                    "sk": "LOCK#GLOBAL",
                    "run_id": run_id,
                    "status": "running",
                    "created_at": now.isoformat(),
                    "expires_at": now_epoch + GLOBAL_LEASE_SECONDS,
                },
                ConditionExpression="attribute_not_exists(pk) OR expires_at < :now",
                ExpressionAttributeValues={":now": now_epoch},
            )
        except Exception as exc:
            if getattr(exc, "response", {}).get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                self.claim_failure_reason = "another-bba-run-is-active"
                return False
            raise
        self.input_digest = input_digest
        run_sort_key = "RUN#" + now.strftime("%Y%m%dT%H%M%S.%fZ") + "#" + run_id
        try:
            self.table.put_item(
                Item={
                    "pk": TENANT_PK,
                    "sk": "LOCK#" + run_id,
                    "run_id": run_id,
                    "status": "running",
                    "created_at": now.isoformat(),
                    "run_sort_key": run_sort_key,
                    "attempt": 1,
                    "lease_expires_at": now_epoch + GLOBAL_LEASE_SECONDS,
                    # Retain the idempotency claim for the same window as its
                    # run evidence; recovery never replays an ambiguous agent.
                    "expires_at": now_epoch + RETENTION_DAYS * 86400,
                    **({"input_digest": input_digest} if input_digest else {}),
                },
                ConditionExpression="attribute_not_exists(pk) AND attribute_not_exists(sk)",
            )
            self.attempt_number = 1
            self.run_sort_key = run_sort_key
        except Exception as exc:
            if getattr(exc, "response", {}).get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                existing = self._query_one("LOCK#" + run_id)
                if existing is None:
                    self._release_global(run_id, now, "duplicate-run")
                    self.claim_failure_reason = "duplicate-run-id"
                    return False
                if input_digest is None or existing.get("input_digest") != input_digest:
                    self._release_global(run_id, now, "run-input-mismatch")
                    self.claim_failure_reason = "run-input-mismatch"
                    return False
                status = existing.get("status")
                lease_expires = existing.get("lease_expires_at")
                stored_attempt = existing.get("attempt")
                attempt = self._usage_count(stored_attempt)
                lease_expiry = self._integer(lease_expires)
                resumable = status == "interrupted" or (
                    status == "running"
                    and lease_expiry is not None
                    and lease_expiry <= now_epoch
                )
                if not resumable:
                    self._release_global(run_id, now, "duplicate-run")
                    self.claim_failure_reason = "duplicate-run-id"
                    return False
                self.recovery_uncertain_agent = existing.get("active_agent")
                if self.recovery_uncertain_agent is not None and (
                    not isinstance(self.recovery_uncertain_agent, str)
                    or self.recovery_uncertain_agent not in AGENT_BY_ID
                ):
                    self._release_global(run_id, now, "recovery-active-agent-invalid")
                    self.claim_failure_reason = "recovery-active-agent-invalid"
                    return False
                if attempt < 1 or attempt >= MAX_RUN_ATTEMPTS:
                    self._release_global(run_id, now, "recovery-attempt-limit")
                    self.claim_failure_reason = "recovery-attempt-limit"
                    return False
                try:
                    self.table.update_item(
                        Key={"pk": TENANT_PK, "sk": "LOCK#" + run_id},
                        UpdateExpression=(
                            "SET #s = :running, lease_expires_at = :lease, "
                            "#attempt = if_not_exists(#attempt, :zero) + :one"
                        ),
                        ExpressionAttributeNames={"#s": "status", "#attempt": "attempt"},
                        ExpressionAttributeValues={
                            ":running": "running",
                            ":interrupted": "interrupted",
                            ":run_id": run_id,
                            ":digest": input_digest,
                            ":now": now_epoch,
                            ":lease": now_epoch + GLOBAL_LEASE_SECONDS,
                            ":zero": 0,
                            ":one": 1,
                            ":attempt_limit": MAX_RUN_ATTEMPTS,
                        },
                        ConditionExpression=(
                            "run_id = :run_id AND input_digest = :digest AND "
                            "#attempt < :attempt_limit AND "
                            "(#s = :interrupted OR (#s = :running AND lease_expires_at <= :now))"
                        ),
                    )
                except Exception as update_exc:
                    self._release_global(run_id, now, "resume-claim-failed")
                    if getattr(update_exc, "response", {}).get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                        self.claim_failure_reason = "duplicate-run-id"
                        return False
                    raise
                self.resumed = True
                self.attempt_number = attempt + 1
                self.run_sort_key = existing.get("run_sort_key")
                if not isinstance(self.run_sort_key, str) or not self.run_sort_key.startswith("RUN#"):
                    self._release_global(run_id, now, "resume-key-missing")
                    self.claim_failure_reason = "duplicate-run-id"
                    self.resumed = False
                    return False
                self.claim_failure_reason = None
                return True
            try:
                self._release_global(run_id, now, "run-claim-failed")
            except Exception:
                # A failed release is bounded by the global lease expiration.
                pass
            raise
        self.claim_failure_reason = None
        return True

    def begin_agent(self, run_id: str, agent_id: str) -> None:
        if (
            not RUN_ID.fullmatch(run_id)
            or not AGENT_ID.fullmatch(agent_id)
            or agent_id not in AGENT_BY_ID
        ):
            raise ValueError("Invalid BBA agent lease identity.")
        now = self._now()
        epoch = int(now.timestamp())
        self.table.update_item(
            Key={"pk": TENANT_PK, "sk": "LOCK#" + run_id},
            UpdateExpression=(
                "SET active_agent = :agent, active_agent_started_at = :started, "
                "lease_expires_at = :lease"
            ),
            ExpressionAttributeValues={
                ":agent": agent_id,
                ":started": now.isoformat(),
                ":lease": epoch + GLOBAL_LEASE_SECONDS,
                ":run_id": run_id,
                ":running": "running",
            },
            ConditionExpression="run_id = :run_id AND #s = :running",
            ExpressionAttributeNames={"#s": "status"},
        )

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

    def checkpoint(
        self,
        run_id: str,
        agent_id: str,
        report: dict,
        usage: dict,
        *,
        input_digest: str | None = None,
    ) -> None:
        digest = input_digest or self.input_digest
        if (
            not RUN_ID.fullmatch(run_id)
            or not AGENT_ID.fullmatch(agent_id)
            or not isinstance(digest, str)
            or not INPUT_DIGEST.fullmatch(digest)
        ):
            raise ValueError("Invalid BBA checkpoint identity.")
        # Do not persist input prompts, tool payloads, raw evidence or AWS secrets.
        report_fields = (
            "run_id", "agent_id", "status", "summary", "facts", "hypotheses",
            "evidence_refs", "missing_data", "recommendation",
            "human_approval_required", "actions_taken",
        )
        safe_report = {key: report[key] for key in report_fields}
        safe_usage_fields = (
            "model_id", "model_ids", "status", "request_count", "tool_call_count",
            "input_tokens", "output_tokens", "total_tokens", "elapsed_ms",
            "request_ids", "fallback_count", "fallback_errors", "retry_count",
            "usage_uncertain", "error_code", "cost_usd", "cost_note",
        )
        safe_usage = {
            key: usage[key] for key in safe_usage_fields if key in usage
        }
        projection = {
            "schema": "bakata-bba-agent-checkpoint-v1",
            "input_digest": digest,
            "report": safe_report,
            "runtime_status": report.get("runtime_status"),
            "usage": safe_usage,
        }
        encoded = json.dumps(
            projection, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        if len(encoded.encode("utf-8")) > 16_000:
            raise ValueError("Agent checkpoint exceeds storage limit.")
        now = self._now()
        self.table.put_item(
            Item={
                "pk": TENANT_PK,
                "sk": "AGENT#" + run_id + "#" + agent_id,
                "run_id": run_id,
                "agent_id": agent_id,
                "input_digest": digest,
                "kind": "agent-checkpoint",
                "payload": encoded,
                "created_at": now.isoformat(),
                "expires_at": int((now + timedelta(days=RETENTION_DAYS)).timestamp()),
            },
            ConditionExpression="attribute_not_exists(pk) AND attribute_not_exists(sk)",
        )
        self.table.update_item(
            Key={"pk": TENANT_PK, "sk": "LOCK#" + run_id},
            UpdateExpression="REMOVE active_agent, active_agent_started_at",
            ExpressionAttributeValues={":run_id": run_id, ":running": "running"},
            ExpressionAttributeNames={"#s": "status"},
            ConditionExpression="run_id = :run_id AND #s = :running",
        )

    def checkpoints(self, run_id: str, input_digest: str) -> dict[str, dict]:
        if (
            not isinstance(run_id, str)
            or not RUN_ID.fullmatch(run_id)
            or not isinstance(input_digest, str)
            or not INPUT_DIGEST.fullmatch(input_digest)
        ):
            raise ValueError("Invalid BBA checkpoint lookup.")
        response = self.table.query(
            KeyConditionExpression="pk = :pk AND begins_with(sk, :prefix)",
            ExpressionAttributeValues={
                ":pk": TENANT_PK,
                ":prefix": "AGENT#" + run_id + "#",
            },
            ConsistentRead=True,
            ScanIndexForward=True,
            Limit=MAX_CHECKPOINTS_PER_RUN + 1,
        )
        rows = response.get("Items", [])
        if len(rows) > MAX_CHECKPOINTS_PER_RUN:
            raise ValueError("BBA checkpoint count exceeds the pipeline limit.")
        recovered = {}
        for item in rows:
            agent_id = item.get("agent_id")
            if (
                item.get("run_id") != run_id
                or item.get("input_digest") != input_digest
                or not isinstance(agent_id, str)
                or not AGENT_ID.fullmatch(agent_id)
                or agent_id not in AGENT_BY_ID
                or agent_id in recovered
                or not isinstance(item.get("payload"), str)
            ):
                raise ValueError("BBA checkpoint identity or input digest mismatch.")
            try:
                payload = json.loads(item["payload"])
            except (json.JSONDecodeError, RecursionError) as exc:
                raise ValueError("BBA checkpoint payload is invalid.") from exc
            if (
                not isinstance(payload, dict)
                or payload.get("schema") != "bakata-bba-agent-checkpoint-v1"
                or payload.get("input_digest") != input_digest
                or payload.get("runtime_status") not in {"completed", "blocked"}
                or not isinstance(payload.get("report"), dict)
                or not isinstance(payload.get("usage"), dict)
            ):
                raise ValueError("BBA checkpoint payload is invalid.")
            report = dict(payload["report"])
            expected_report_fields = {
                "run_id", "agent_id", "status", "summary", "facts", "hypotheses",
                "evidence_refs", "missing_data", "recommendation",
                "human_approval_required", "actions_taken",
            }
            allowed_usage_fields = {
                "model_id", "model_ids", "status", "request_count", "tool_call_count",
                "input_tokens", "output_tokens", "total_tokens", "elapsed_ms",
                "request_ids", "fallback_count", "fallback_errors", "retry_count",
                "usage_uncertain", "error_code", "cost_usd", "cost_note",
            }
            if (
                set(report) != expected_report_fields
                or set(payload["usage"]) - allowed_usage_fields
                or not {
                    "model_id", "status", "request_count", "tool_call_count",
                    "input_tokens", "output_tokens", "total_tokens",
                }.issubset(payload["usage"])
            ):
                raise ValueError("BBA checkpoint payload is invalid.")
            report["runtime_status"] = payload["runtime_status"]
            if report.get("agent_id") != agent_id or report.get("run_id") != run_id:
                raise ValueError("BBA checkpoint report identity mismatch.")
            recovered[agent_id] = {
                "report": report,
                "usage": payload["usage"],
            }
        return recovered

    def interrupt(self, run_id: str, reason_code: str = "runtime-interrupted") -> None:
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            raise ValueError("Invalid BBA interruption identity.")
        if not isinstance(reason_code, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", reason_code):
            reason_code = "runtime-interrupted"
        now = self._now()
        epoch = int(now.timestamp())
        self.table.update_item(
            Key={"pk": TENANT_PK, "sk": "LOCK#" + run_id},
            UpdateExpression=(
                "SET #s = :interrupted, lease_expires_at = :expired, "
                "interrupted_at = :at, error_code = :error"
            ),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":interrupted": "interrupted",
                ":expired": epoch - 1,
                ":at": now.isoformat(),
                ":error": reason_code,
                ":run_id": run_id,
                ":running": "running",
            },
            ConditionExpression="run_id = :run_id AND #s = :running",
        )
        try:
            self._release_global(run_id, now, "interrupted")
        except Exception:
            # The 30-minute lease remains a bounded recovery path if release is uncertain.
            pass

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
            "facts": row.get("facts", [])[:4],
            "hypotheses": row.get("hypotheses", [])[:4],
            "evidence_refs": row.get("evidence_refs", [])[:12],
            "missing_data": row.get("missing_data", [])[:4],
            "recommendation": row.get("recommendation", "")[:1200],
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
        telemetry_fields = (
            "agent_id", "model_id", "model_ids", "status", "request_count",
            "tool_call_count", "input_tokens", "output_tokens", "total_tokens",
            "elapsed_ms", "request_ids", "fallback_count", "fallback_errors",
            "retry_count", "usage_uncertain", "error_code", "cost_usd", "cost_note",
        )
        raw_telemetry = result.get("telemetry", [])
        if not isinstance(raw_telemetry, list) or len(raw_telemetry) > MAX_CHECKPOINTS_PER_RUN:
            raise ValueError("BBA telemetry exceeds the pipeline limit.")
        telemetry_projection = [
            {key: event[key] for key in telemetry_fields if key in event}
            for event in raw_telemetry
            if isinstance(event, dict)
        ]
        payload = {
            "schema": "bakata-bba-memory-v1",
            "run_id": run_id,
            "input_digest": result.get("input_digest"),
            "status": result.get("status"),
            "reports": report_projection,
            "telemetry": telemetry_projection,
            "usage": safe_usage,
            "runtime_trace": result.get("runtime_trace", {}),
            "human_approval_required": True,
            "actions_taken": [],
        }
        encoded = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        if len(encoded.encode("utf-8")) > MAX_MEMORY_BYTES:
            raise ValueError("Run memory exceeds storage limit.")
        now = self._now()
        sort_key = self.run_sort_key
        if not isinstance(sort_key, str) or not sort_key.startswith("RUN#"):
            lock = self._query_one("LOCK#" + run_id)
            sort_key = lock.get("run_sort_key") if isinstance(lock, dict) else None
        if not isinstance(sort_key, str) or not sort_key.startswith("RUN#"):
            raise ValueError("BBA run summary key is unavailable.")
        run_item = {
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
        }
        try:
            self.table.put_item(
                Item=run_item,
                ConditionExpression="attribute_not_exists(pk) AND attribute_not_exists(sk)",
            )
        except Exception as exc:
            if getattr(exc, "response", {}).get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            existing = self._query_one(sort_key)
            try:
                existing_payload = (
                    json.loads(existing["payload"])
                    if isinstance(existing, dict) and isinstance(existing.get("payload"), str)
                    else None
                )
            except (json.JSONDecodeError, RecursionError):
                existing_payload = None
            expected_stable = {
                key: value for key, value in payload.items() if key != "runtime_trace"
            }
            existing_stable = (
                {key: value for key, value in existing_payload.items() if key != "runtime_trace"}
                if isinstance(existing_payload, dict) else None
            )
            if existing_stable != expected_stable:
                raise ValueError("BBA run summary conflicts with persisted recovery evidence.") from None
        self.table.update_item(
            Key={"pk": TENANT_PK, "sk": "LOCK#" + run_id},
            UpdateExpression=(
                "SET #s = :status, finished_at = :finished, lease_expires_at = :expired "
                "REMOVE active_agent, active_agent_started_at"
            ),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":status": result.get("status", "unknown"),
                ":finished": now.isoformat(),
                ":expired": int(now.timestamp()) - 1,
                ":run_id": run_id,
                ":running": "running",
            },
            ConditionExpression="run_id = :run_id AND #s = :running",
        )
        self._release_global(run_id, now, result.get("status", "completed"))

    @staticmethod
    def digest(value: bytes) -> str:
        return hashlib.sha256(value).hexdigest()

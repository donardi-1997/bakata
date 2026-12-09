#!/usr/bin/env python3
"""Reproducible BCS monthly cost model.

Inputs are a versioned rate card (infra/bcs/rate-card.json) and an explicit
conversation profile. Every number is derived from published rates; the model
never contacts AWS or Meta.

Usage:
  python scripts/bcs_cost_model.py --format md
  python scripts/bcs_cost_model.py --format json --volumes 100,500
"""
import argparse
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_RATE_CARD = Path(__file__).resolve().parent.parent / "infra" / "bcs" / "rate-card.json"
DEFAULT_VOLUMES = (100, 500, 1000, 5000, 10000)


@dataclass(frozen=True)
class Profile:
    """Monthly usage per conversation. Conservative, documented assumptions."""

    inbound_messages: float = 6.0
    outbound_service: float = 3.0
    outbound_utility: float = 1.0
    outbound_marketing: float = 0.5
    ai_calls: float = 0.8
    ai_input_tokens: int = 900
    ai_output_tokens: int = 160
    lambda_invocations: float = 4.0
    lambda_gb_seconds_each: float = 0.05
    dynamodb_writes: float = 6.0
    dynamodb_reads: float = 4.0
    sqs_requests: float = 4.0
    logs_kb: float = 4.0
    storage_gb: float = 0.00002
    alarms: int = 3


def load_rate_card(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != "bakata-bcs-rate-card-v1":
        raise ValueError("unsupported rate card schema")
    if data.get("currency") != "USD":
        raise ValueError("rate card must be USD")
    if data.get("market") != "CO":
        raise ValueError("rate card must target Colombia")
    return data


def _meta_fee(rates: dict, profile: Profile, volume: int) -> float:
    card = rates["meta"]["CO"]
    service = profile.outbound_service * volume
    free_service = min(service, float(rates["meta"]["free_service_messages_per_number_month"]))
    billable_service = service - free_service
    return (
        billable_service * card["service"]
        + profile.outbound_utility * volume * card["utility"]
        + profile.outbound_marketing * volume * card["marketing"]
    )


def estimate(volume: int, rates: dict, profile: Profile) -> dict:
    if volume < 0:
        raise ValueError("volume must be non-negative")
    infra = rates["aws_infrastructure"]
    eums = rates["aws_end_user_messaging"]
    meta = _meta_fee(rates, profile, volume)

    outbound = (profile.outbound_service + profile.outbound_utility + profile.outbound_marketing) * volume
    inbound = profile.inbound_messages * volume
    aws_messaging = outbound * eums["outbound_per_message"] + inbound * eums["inbound_per_message"]

    model = rates["bedrock"]["amazon.nova-lite-v1:0"]
    ai_calls = profile.ai_calls * volume
    bedrock = ai_calls * (
        profile.ai_input_tokens * model["input_per_mtok"] / 1_000_000
        + profile.ai_output_tokens * model["output_per_mtok"] / 1_000_000
    )

    requests = profile.lambda_invocations * volume
    gb_seconds = requests * profile.lambda_gb_seconds_each
    billable_requests = max(0.0, requests - infra["lambda_free_requests_month"])
    billable_gb_seconds = max(0.0, gb_seconds - infra["lambda_free_gb_seconds_month"])
    compute = billable_requests * infra["lambda_request"] + billable_gb_seconds * infra["lambda_gb_second"]

    dynamodb = (
        profile.dynamodb_writes * volume * infra["dynamodb_write_request_unit"]
        + profile.dynamodb_reads * volume * infra["dynamodb_read_request_unit"]
        + profile.storage_gb * volume * infra["dynamodb_storage_gb_month"]
    )
    storage = dynamodb + profile.storage_gb * volume * infra["s3_gb_month"]

    sqs = max(0.0, profile.sqs_requests * volume - infra["sqs_free_requests_month"]) * infra["sqs_request"]
    observability = (
        profile.logs_kb * volume / 1024 / 1024 * infra["cloudwatch_logs_gb"]
        + profile.alarms * infra["cloudwatch_alarm_month"]
    )

    direct_total = meta + bedrock + compute + storage + sqs + observability
    eums_total = direct_total + aws_messaging
    return {
        "conversations": volume,
        "meta_messaging": round(meta, 6),
        "aws_messaging": round(aws_messaging, 6),
        "bedrock_ai": round(bedrock, 6),
        "storage": round(storage, 6),
        "processing": round(compute + sqs, 6),
        "observability": round(observability, 6),
        "total_meta_direct": round(direct_total, 6),
        "total_aws_eums": round(eums_total, 6),
    }


def _md(rows: list[dict]) -> str:
    header = ("| Conversaciones/mes | Meta mensajería | AWS mensajería (EUMS) | Bedrock | Almacenamiento "
              "| Procesamiento | Observabilidad | Total Meta directa | Total con EUMS |")
    sep = "|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
    lines = [header, sep]
    for row in rows:
        lines.append(
            f"| {row['conversations']:,} | ${row['meta_messaging']:.4f} | ${row['aws_messaging']:.4f} "
            f"| ${row['bedrock_ai']:.4f} | ${row['storage']:.4f} | ${row['processing']:.4f} "
            f"| ${row['observability']:.4f} | ${row['total_meta_direct']:.4f} | ${row['total_aws_eums']:.4f} |"
            .replace(",", ".")
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rate-card", type=Path, default=DEFAULT_RATE_CARD)
    parser.add_argument("--volumes", default=",".join(str(v) for v in DEFAULT_VOLUMES))
    parser.add_argument("--format", choices=("md", "json"), default="md")
    parser.add_argument("--profile", type=Path, help="optional JSON file overriding Profile fields")
    args = parser.parse_args(argv)

    rates = load_rate_card(args.rate_card)
    profile = Profile()
    if args.profile:
        overrides = json.loads(args.profile.read_text(encoding="utf-8"))
        unknown = set(overrides) - set(asdict(profile))
        if unknown:
            raise SystemExit(f"unknown profile fields: {sorted(unknown)}")
        profile = Profile(**{**asdict(profile), **overrides})

    volumes = [int(v) for v in args.volumes.split(",") if v.strip()]
    rows = [estimate(v, rates, profile) for v in volumes]
    if args.format == "json":
        print(json.dumps({"profile": asdict(profile), "rows": rows}, indent=2))
    else:
        print(_md(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

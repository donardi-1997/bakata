#!/usr/bin/env python3
"""Offline economic benchmark of the Bedrock models available to BCS.

It never calls AWS. Cost per call comes from the versioned rate card; latency
and quality are explicitly NOT measured offline. A live run needs operator
credentials and spend authorization, so it is refused here.

Usage:
  python scripts/bcs_bedrock_bench.py --format md
  python scripts/bcs_bedrock_bench.py --format json --calls 5000
"""
import argparse
import json
from pathlib import Path

RATE_CARD = Path(__file__).resolve().parent.parent / "infra" / "bcs" / "rate-card.json"
WORKLOAD = {"calls": 1000, "input_tokens": 900, "output_tokens": 160}


def load_models(path=RATE_CARD):
    rates = json.loads(Path(path).read_text(encoding="utf-8"))
    if rates.get("schema") != "bakata-bcs-rate-card-v1":
        raise ValueError("unsupported rate card schema")
    models = {}
    for name, prices in (rates.get("bedrock") or {}).items():
        if not isinstance(prices, dict):
            raise ValueError("invalid model entry")
        input_price, output_price = prices.get("input_per_mtok"), prices.get("output_per_mtok")
        if not isinstance(input_price, (int, float)) or not isinstance(output_price, (int, float)):
            raise ValueError("invalid model price")
        if input_price < 0 or output_price < 0:
            raise ValueError("negative model price")
        models[name] = {"input_per_mtok": float(input_price), "output_per_mtok": float(output_price)}
    if not models:
        raise ValueError("no models in the rate card")
    return models


def estimate(models, calls=WORKLOAD["calls"], input_tokens=WORKLOAD["input_tokens"], output_tokens=WORKLOAD["output_tokens"]):
    """Deterministic cost comparison. Latency and quality are always unknown."""
    if calls <= 0 or input_tokens < 0 or output_tokens < 0:
        raise ValueError("invalid workload")
    rows = []
    for name, prices in models.items():
        per_call = input_tokens * prices["input_per_mtok"] / 1_000_000 + output_tokens * prices["output_per_mtok"] / 1_000_000
        rows.append({
            "model": name,
            "usd_per_call": round(per_call, 8),
            "usd_per_calls": round(per_call * calls, 6),
            "latency_ms": None,
            "quality": "not-measured",
        })
    return sorted(rows, key=lambda row: (row["usd_per_calls"], row["model"]))


def render_markdown(rows, calls):
    lines = [f"| Modelo | USD/llamada | USD/{calls} llamadas | Latencia | Calidad |",
             "|---|---:|---:|---|---|"]
    for row in rows:
        lines.append(f"| {row['model']} | {row['usd_per_call']:.8f} | {row['usd_per_calls']:.6f} "
                     f"| no medida | no medida |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rate-card", type=Path, default=RATE_CARD)
    parser.add_argument("--calls", type=int, default=WORKLOAD["calls"])
    parser.add_argument("--input-tokens", type=int, default=WORKLOAD["input_tokens"])
    parser.add_argument("--output-tokens", type=int, default=WORKLOAD["output_tokens"])
    parser.add_argument("--format", choices=("md", "json"), default="md")
    parser.add_argument("--live", action="store_true", help="refused: needs credentials and spend authorization")
    args = parser.parse_args(argv)
    if args.live:
        print("live benchmark refused: AWS credentials and explicit spend authorization are required", flush=True)
        return 2
    rows = estimate(load_models(args.rate_card), args.calls, args.input_tokens, args.output_tokens)
    if args.format == "json":
        print(json.dumps({"workload": {"calls": args.calls, "input_tokens": args.input_tokens,
                                       "output_tokens": args.output_tokens},
                          "latency": "not-measured", "quality": "not-measured", "rows": rows}, indent=2))
    else:
        print(render_markdown(rows, args.calls))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

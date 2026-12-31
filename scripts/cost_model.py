#!/usr/bin/env python3
"""Small GPU-serving cost calculator.

Examples:
  python3 scripts/cost_model.py --hourly 0.825 \
    --output-tokens-per-s 3356.5 --output-tokens-per-s 3344.5 \
    --output-tokens-per-s 3551.8 --output-tokens-per-s 3436.5 \
    --output-tokens-per-s 3473.7 \
    --input-tokens-per-s 19129.5

  # Read throughput from one or more bench/gateway_bench CSV files
  python3 scripts/cost_model.py --hourly 0.825 --csv gateway_results.csv
"""

import argparse
import csv
import statistics


def per_million(hourly_cost: float, tokens_per_second: float) -> float:
    if tokens_per_second <= 0:
        raise ValueError("tokens_per_second must be positive")
    return hourly_cost / (tokens_per_second * 3600.0) * 1_000_000.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hourly", type=float, required=True, help="total $/hour for the serving hardware")
    ap.add_argument("--output-tokens-per-s", type=float, action="append", default=[])
    ap.add_argument("--input-tokens-per-s", type=float, default=None)
    ap.add_argument("--csv", action="append", default=[], help="bench CSV containing tokens_per_s")
    ap.add_argument("--cny-per-usd", type=float, default=7.2)
    args = ap.parse_args()

    output_rates = list(args.output_tokens_per_s)
    for path in args.csv:
        with open(path, newline="", encoding="utf-8") as f:
            # gateway_bench writes one row; scripts/bench.py writes one row per level.
            for row in csv.DictReader(f):
                value = row.get("tokens_per_s")
                if value not in (None, ""):
                    output_rates.append(float(value))
    if not output_rates:
        ap.error("provide --output-tokens-per-s or a CSV containing tokens_per_s")

    print(f"hourly cost: ${args.hourly:.4f}/h  "
          f"(month, 24x7 (30d): ${args.hourly * 24 * 30:.2f})")
    print(f"output tok/s samples: {', '.join(f'{x:.1f}' for x in output_rates)}")
    print(f"mean/median: {statistics.mean(output_rates):.1f} / "
          f"{statistics.median(output_rates):.1f} tok/s")
    for rate in output_rates:
        print(f"  {rate:8.1f} tok/s -> ${per_million(args.hourly, rate):.4f} "
              f"/ 1M output tokens")
    print(f"mean     -> ${per_million(args.hourly, statistics.mean(output_rates)):.4f} "
          f"/ 1M output tokens")
    if args.input_tokens_per_s:
        print(f"mean input {args.input_tokens_per_s:.1f} tok/s -> "
              f"${per_million(args.hourly, args.input_tokens_per_s):.4f} / 1M input tokens")
        total = statistics.mean(output_rates) + args.input_tokens_per_s
        print(f"combined {total:.1f} tok/s -> "
              f"${per_million(args.hourly, total):.4f} / 1M total tokens")
    print(f"in CNY at {args.cny_per_usd:g} CNY/USD: "
          f"${per_million(args.hourly, statistics.mean(output_rates)):.4f}"
          f" = ¥{per_million(args.hourly, statistics.mean(output_rates)) * args.cny_per_usd:.4f}"
          f" / 1M output tokens")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

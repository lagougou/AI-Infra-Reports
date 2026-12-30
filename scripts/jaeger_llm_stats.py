#!/usr/bin/env python3
"""Aggregate gen_ai.latency.* tags from Jaeger vllm-single llm_request spans.

Run inside a Pod that can resolve the Jaeger Service, for example the existing
`loadgen` Pod:

    python3 /tmp/jaeger_llm_stats.py --lookback 15m --max-tokens 128

Only Python's standard library is required; this intentionally avoids jq /
third-party packages. The numbers are the server-side vLLM spans only; a
client-side OTel span (and a proper parent span) is a separate experiment.
"""

from __future__ import annotations

import argparse
import json
import urllib.parse
import urllib.request


def pct(values, p):
    if not values:
        return None
    s = sorted(values)
    idx = max(0, min(len(s) - 1, int(round(p / 100.0 * (len(s) - 1)))))
    return s[idx]


def as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def ms(value):
    return None if value is None else value * 1000.0


def fmt(value):
    if value is None:
        return "-"
    if abs(value) >= 100:
        return f"{value:.1f}"
    return f"{value:.2f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://jaeger.monitoring.svc.cluster.local:16686")
    ap.add_argument("--service", default="vllm-single")
    ap.add_argument("--operation", default="llm_request")
    ap.add_argument("--lookback", default="15m")
    ap.add_argument("--limit", type=int, default=1000)
    ap.add_argument("--max-tokens", type=int, default=128,
                    help="Only include spans whose gen_ai.request.max_tokens equals this")
    args = ap.parse_args()

    query = urllib.parse.urlencode({
        "service": args.service,
        "limit": args.limit,
        "lookback": args.lookback,
    })
    url = f"{args.url.rstrip('/')}/api/traces?{query}"
    with urllib.request.urlopen(url, timeout=30) as resp:
        payload = json.load(resp)

    tags_by_span = []
    for trace in payload.get("data") or []:
        for span in trace.get("spans") or []:
            if span.get("operationName") != args.operation:
                continue
            tags = {t.get("key"): t.get("value") for t in span.get("tags") or []}
            mt = as_float(tags.get("gen_ai.request.max_tokens"))
            if args.max_tokens is not None and (mt is None or int(mt) != args.max_tokens):
                continue
            tags_by_span.append(tags)

    print(f"service={args.service} operation={args.operation} "
          f"lookback={args.lookback} traces={len(payload.get('data') or [])} "
          f"matched_spans={len(tags_by_span)} filter_max_tokens={args.max_tokens}")
    if not tags_by_span:
        print("no matching spans")
        return

    fields = [
        ("TTFT", "gen_ai.latency.time_to_first_token", 1000.0),
        ("queue", "gen_ai.latency.time_in_queue", 1000.0),
        ("prefill", "gen_ai.latency.time_in_model_prefill", 1000.0),
        ("decode", "gen_ai.latency.time_in_model_decode", 1000.0),
        ("inference", "gen_ai.latency.time_in_model_inference", 1000.0),
        ("e2e", "gen_ai.latency.e2e", 1000.0),
        ("prompt_tokens", "gen_ai.usage.prompt_tokens", 1.0),
        ("completion_tokens", "gen_ai.usage.completion_tokens", 1.0),
    ]
    print(f"{'metric':<18}{'n':>5}{'p50':>12}{'p95':>12}{'p99':>12}")
    for label, key, scale in fields:
        vals = [as_float(t.get(key)) for t in tags_by_span]
        vals = [v * scale for v in vals if v is not None]
        if not vals:
            continue
        print(f"{label:<18}{len(vals):>5}{fmt(pct(vals, 50)):>12}"
              f"{fmt(pct(vals, 95)):>12}{fmt(pct(vals, 99)):>12}")

    # These are derived only from the tags above, to make the decomposition explicit.
    ttft_minus = []
    e2e_minus = []
    for t in tags_by_span:
        ttft = as_float(t.get("gen_ai.latency.time_to_first_token"))
        q = as_float(t.get("gen_ai.latency.time_in_queue"))
        prefill = as_float(t.get("gen_ai.latency.time_in_model_prefill"))
        e2e = as_float(t.get("gen_ai.latency.e2e"))
        inference = as_float(t.get("gen_ai.latency.time_in_model_inference"))
        if None not in (ttft, q, prefill):
            ttft_minus.append((ttft - q - prefill) * 1000.0)
        if None not in (e2e, inference):
            e2e_minus.append((e2e - inference) * 1000.0)
    if ttft_minus:
        print(f"TTFT - queue - prefill p50={fmt(pct(ttft_minus, 50))}ms "
              f"p95={fmt(pct(ttft_minus, 95))}ms (ms)")
    if e2e_minus:
        print(f"e2e - inference p50={fmt(pct(e2e_minus, 50))}ms "
              f"p95={fmt(pct(e2e_minus, 95))}ms (ms)")


if __name__ == "__main__":
    main()

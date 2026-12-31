#!/usr/bin/env python3
"""Pair llm-bench client spans with vllm-single llm_request spans by trace ID.

Run inside the loadgen Pod after a traced benchmark:

    python3 /tmp/jaeger_pair_stats.py --lookback 15m --max-tokens 128

Only the standard library is used, so the vLLM probe image needs no extra
packages. Warmup requests have a vLLM span but no client span and are skipped.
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
    i = max(0, min(len(s) - 1, int(round(p / 100.0 * (len(s) - 1)))))
    return s[i]


def num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def tags_of(span):
    return {t.get("key"): t.get("value") for t in span.get("tags") or []}


def fmt(v):
    if v is None:
        return "-"
    return f"{v:.1f}" if abs(v) >= 100 else f"{v:.2f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://jaeger.monitoring.svc.cluster.local:16686")
    ap.add_argument("--trace-service", default="llm-bench")
    ap.add_argument("--server-service", default="vllm-single")
    ap.add_argument("--lookback", default="15m")
    ap.add_argument("--limit", type=int, default=1000)
    ap.add_argument("--max-tokens", type=int, default=128)
    args = ap.parse_args()

    query = urllib.parse.urlencode({
        "service": args.trace_service,
        "limit": args.limit,
        "lookback": args.lookback,
    })
    url = f"{args.url.rstrip('/')}/api/traces?{query}"
    with urllib.request.urlopen(url, timeout=60) as resp:
        payload = json.load(resp)

    pairs = []
    for trace in payload.get("data") or []:
        processes = trace.get("processes") or {}
        client = server = None
        for span in trace.get("spans") or []:
            proc = processes.get(span.get("processID"), {})
            svc = proc.get("serviceName")
            if svc == args.trace_service and span.get("operationName") == "bench.chat.completions":
                client = span
            if svc == args.server_service and span.get("operationName") == "llm_request":
                server = span
        if client is None or server is None:
            continue
        ctags = tags_of(client)
        stags = tags_of(server)
        mt = num(stags.get("gen_ai.request.max_tokens"))
        if args.max_tokens is not None and (mt is None or int(mt) != args.max_tokens):
            continue

        c_dur = client.get("duration", 0) / 1000.0
        s_dur = server.get("duration", 0) / 1000.0
        start_gap = (server.get("startTime", 0) - client.get("startTime", 0)) / 1000.0
        end_gap = (
            client.get("startTime", 0) + client.get("duration", 0)
            - server.get("startTime", 0) - server.get("duration", 0)
        ) / 1000.0
        c_ttft = num(ctags.get("bench.ttft_ms"))
        s_ttft = num(stags.get("gen_ai.latency.time_to_first_token"))
        s_ttft = None if s_ttft is None else s_ttft * 1000.0
        s_e2e = num(stags.get("gen_ai.latency.e2e"))
        s_e2e = None if s_e2e is None else s_e2e * 1000.0
        queue = num(stags.get("gen_ai.latency.time_in_queue"))
        prefill = num(stags.get("gen_ai.latency.time_in_model_prefill"))
        decode = num(stags.get("gen_ai.latency.time_in_model_decode"))
        pairs.append({
            "client_dur": c_dur,
            "server_dur": s_dur,
            "dur_gap": c_dur - s_dur,
            "start_gap": start_gap,
            "end_gap": end_gap,
            "client_ttft": c_ttft,
            "server_ttft": s_ttft,
            "ttft_gap": None if None in (c_ttft, s_ttft) else c_ttft - s_ttft,
            "server_e2e": s_e2e,
            "queue": None if queue is None else queue * 1000.0,
            "prefill": None if prefill is None else prefill * 1000.0,
            "decode": None if decode is None else decode * 1000.0,
        })

    print(f"traces_returned={len(payload.get('data') or [])} "
          f"matched_pairs={len(pairs)} max_tokens={args.max_tokens}")
    if not pairs:
        print("no matching client/server span pairs")
        return

    fields = [
        ("client_span_duration", "client_dur"),
        ("server_span_duration", "server_dur"),
        ("client-server duration", "dur_gap"),
        ("client start -> server start", "start_gap"),
        ("server end -> client end", "end_gap"),
        ("client TTFT", "client_ttft"),
        ("server TTFT", "server_ttft"),
        ("client-server TTFT", "ttft_gap"),
        ("server e2e", "server_e2e"),
        ("server queue", "queue"),
        ("server prefill", "prefill"),
        ("server decode", "decode"),
    ]
    print(f"{'metric (ms)':<30}{'n':>5}{'p50':>10}{'p95':>10}{'p99':>10}")
    for label, key in fields:
        vals = [v for v in (p.get(key) for p in pairs) if v is not None]
        if not vals:
            continue
        print(f"{label:<30}{len(vals):>5}{fmt(pct(vals, 50)):>10}"
              f"{fmt(pct(vals, 95)):>10}{fmt(pct(vals, 99)):>10}")


if __name__ == "__main__":
    main()

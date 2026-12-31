#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LLM 推理服务压测脚本（OpenAI 兼容接口，流式）

用法:
  python bench.py --model Qwen2.5-3B \
      --concurrency 1,2,4,8,16,32 \
      --max-tokens 128 --prompt-chars 800 \
      --requests-per-level 0 --out results.csv

说明:
  - 每个并发档位跑 N 个请求（0 表示自动 = max(并发*4, 8)）
  - 通过流式 SSE 测 TTFT（首 token 延迟）
  - TPOT = (总耗时 - TTFT) / (输出token数 - 1)
  - 吞吐 = 总输出 token / 该档位墙钟时间

可选 OTel 客户端 tracing（需要镜像里有 opentelemetry SDK/exporter）:
  --trace-endpoint http://jaeger.monitoring.svc.cluster.local:4317 \
  --trace-service llm-bench
  每个正式请求会生成一个 client span，并注入 W3C traceparent 给 vLLM。
"""
import argparse
import asyncio
import csv
import json
import time
import uuid

import aiohttp


def build_prompt(chars: int) -> str:
    base = (
        "在大模型推理服务中，Prefill 阶段负责一次性处理输入序列，Decode 阶段负责逐 token 生成。"
        "KV Cache 缓存注意力计算中的键值，避免重复计算；PagedAttention 用分页方式管理显存，"
        "Continuous Batching 让不同请求在同一个 batch 中动态进出。"
    )
    s = base
    while len(s) < chars:
        s += base
    return s[:chars] + "\n请用三句话总结上面的内容。"


async def one_request(session, url, model, messages, max_tokens, timeout, headers=None):
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.0,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    t0 = time.perf_counter()
    ttft = None
    n_chunks = 0
    chunk_times = []
    usage = None
    err = None
    try:
        async with session.post(
            url, json=payload, timeout=aiohttp.ClientTimeout(total=timeout),
            headers=headers or {},
        ) as resp:
            if resp.status != 200:
                err = f"HTTP {resp.status}: {(await resp.text())[:200]}"
            else:
                async for raw in resp.content:
                    line = raw.decode("utf-8", "ignore").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    obj = json.loads(data)
                    if obj.get("usage"):
                        usage = obj["usage"]
                    for ch in obj.get("choices") or []:
                        delta = ch.get("delta") or {}
                        if delta.get("content"):
                            ts = time.perf_counter()
                            if ttft is None:
                                ttft = ts - t0
                            n_chunks += 1
                            chunk_times.append(ts)
    except Exception as e:  # noqa: BLE001
        err = repr(e)
    t1 = time.perf_counter()
    if err:
        return {"ok": False, "error": err, "wall": t1 - t0}

    out_tokens = (usage or {}).get("completion_tokens") or n_chunks
    out_tokens = max(int(out_tokens), 0)
    decode_time = (t1 - (t0 + (ttft or 0.0)))
    tpot = None
    if ttft is not None and out_tokens > 1:
        tpot = decode_time / (out_tokens - 1)
    return {
        "ok": True,
        "ttft": ttft if ttft is not None else 0.0,
        "tpot": tpot if tpot is not None else 0.0,
        "e2e": t1 - t0,
        "out_tokens": out_tokens,
        "prompt_tokens": (usage or {}).get("prompt_tokens", 0),
        "itls": [b - a for a, b in zip(chunk_times, chunk_times[1:])],
    }


def pct(values, p):
    if not values:
        return float("nan")
    s = sorted(values)
    k = max(0, min(len(s) - 1, int(round(p / 100.0 * (len(s) - 1)))))
    return s[k]


async def run_level(args, session, level, prompt, timeout, tracer=None):
    n_requests = args.requests_per_level or max(level * 4, 8)
    sem = asyncio.Semaphore(level)
    args.last_trace_id = None
    propagate = None
    if tracer is not None:
        from opentelemetry import propagate as _propagate
        propagate = _propagate
    sample_trace_id = None

    async def worker(_i):
        nonlocal sample_trace_id
        async with sem:
            if args.unique_prompt:
                # 随机前缀：强制击穿 prefix caching，模拟真实流量
                content = f"[req-{uuid.uuid4().hex[:8]}] " + prompt
            else:
                content = prompt
            messages = [{"role": "user", "content": content}]
            if tracer is None:
                return await one_request(
                    session, args.url, args.model, messages, args.max_tokens, timeout
                )
            headers = {}
            with tracer.start_as_current_span("bench.chat.completions") as span:
                span.set_attribute("bench.concurrency", level)
                span.set_attribute("gen_ai.request.model", args.model)
                span.set_attribute("gen_ai.request.max_tokens", args.max_tokens)
                propagate.inject(headers)
                if sample_trace_id is None:
                    trace_id = span.get_span_context().trace_id
                    sample_trace_id = format(trace_id, "032x")
                res = await one_request(
                    session, args.url, args.model, messages, args.max_tokens, timeout,
                    headers=headers,
                )
                if res.get("ok"):
                    span.set_attribute("gen_ai.usage.prompt_tokens", res.get("prompt_tokens", 0))
                    span.set_attribute("gen_ai.usage.completion_tokens", res.get("out_tokens", 0))
                    span.set_attribute("bench.ttft_ms", round(res.get("ttft", 0) * 1000, 2))
                    span.set_attribute("bench.tpot_ms", round(res.get("tpot", 0) * 1000, 2))
                    span.set_attribute("bench.ok", True)
                else:
                    span.set_attribute("bench.ok", False)
                    span.set_attribute("bench.error", res.get("error", "")[:200])
                return res

    # 预热：每个档位前先打 2 个请求，避免首请求 JIT 影响
    for _ in range(args.warmup):
        warm_messages = [{"role": "user", "content": prompt}]
        await one_request(session, args.url, args.model, warm_messages, args.max_tokens, timeout)

    t0 = time.perf_counter()
    results = await asyncio.gather(*[worker(i) for i in range(n_requests)])
    wall = time.perf_counter() - t0

    oks = [r for r in results if r["ok"]]
    errs = [r for r in results if not r["ok"]]
    ttfts = [r["ttft"] for r in oks]
    tpots = [r["tpot"] for r in oks if r["tpot"]]
    e2es = [r["e2e"] for r in oks]
    tokens = sum(r["out_tokens"] for r in oks)
    in_tokens = sum(r["prompt_tokens"] for r in oks)
    itls = [x for r in oks for x in r.get("itls", [])]

    row = {
        "concurrency": level,
        "requests": n_requests,
        "ok": len(oks),
        "err": len(errs),
        "ttft_p50_ms": round(pct(ttfts, 50) * 1000, 1) if ttfts else "",
        "ttft_p95_ms": round(pct(ttfts, 95) * 1000, 1) if ttfts else "",
        "ttft_p99_ms": round(pct(ttfts, 99) * 1000, 1) if ttfts else "",
        "tpot_p50_ms": round(pct(tpots, 50) * 1000, 1) if tpots else "",
        "tpot_p95_ms": round(pct(tpots, 95) * 1000, 1) if tpots else "",
        "tpot_p99_ms": round(pct(tpots, 99) * 1000, 1) if tpots else "",
        "e2e_p50_ms": round(pct(e2es, 50) * 1000, 1) if e2es else "",
        "e2e_p95_ms": round(pct(e2es, 95) * 1000, 1) if e2es else "",
        "req_per_s": round(len(oks) / wall, 2) if wall else "",
        "output_tokens": tokens,
        "tokens_per_s": round(tokens / wall, 1) if wall else "",
        "prompt_tokens_avg": round(in_tokens / len(oks), 1) if oks else "",
        "input_tokens_per_s": round(in_tokens / wall, 1) if wall else "",
        "itl_p50_ms": round(pct(itls, 50) * 1000, 1) if itls else "",
        "itl_p95_ms": round(pct(itls, 95) * 1000, 1) if itls else "",
        "itl_p99_ms": round(pct(itls, 99) * 1000, 1) if itls else "",
    }
    if errs:
        row["first_error"] = errs[0]["error"][:120]
    if tracer is not None and sample_trace_id:
        args.last_trace_id = sample_trace_id
    return row


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000/v1/chat/completions")
    ap.add_argument("--model", default="Qwen2.5-3B")
    ap.add_argument("--concurrency", default="1,2,4,8,16,32")
    ap.add_argument("--requests-per-level", type=int, default=0)
    ap.add_argument("--max-tokens", type=int, default=128)
    ap.add_argument("--prompt-chars", type=int, default=800)
    ap.add_argument("--warmup", type=int, default=2)
    ap.add_argument("--timeout", type=float, default=300)
    ap.add_argument("--unique-prompt", action="store_true",
                    help="每个请求加随机前缀，击穿 prefix caching，模拟真实流量")
    ap.add_argument("--out", default="results.csv")
    ap.add_argument("--trace-endpoint", default="",
                    help="OTLP gRPC endpoint for client spans, e.g. "
                         "http://jaeger.monitoring.svc.cluster.local:4317")
    ap.add_argument("--trace-service", default="llm-bench")
    args = ap.parse_args()

    prompt = build_prompt(args.prompt_chars)

    trace_provider = None
    tracer = None
    if args.trace_endpoint:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        trace_provider = TracerProvider(
            resource=Resource.create({"service.name": args.trace_service})
        )
        trace_provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=args.trace_endpoint, insecure=True))
        )
        trace.set_tracer_provider(trace_provider)
        tracer = trace.get_tracer("llm-bench")
        print(f"client tracing -> {args.trace_endpoint} as {args.trace_service}", flush=True)

    conn = aiohttp.TCPConnector(limit=0)
    timeout = aiohttp.ClientTimeout(total=args.timeout)
    async with aiohttp.ClientSession(connector=conn, timeout=timeout) as session:
        rows = []
        for level in [int(x) for x in args.concurrency.split(",")]:
            row = await run_level(args, session, level, prompt, args.timeout, tracer)
            rows.append(row)
            print(
                f"level={level:>3} ok={row['ok']}/{row['requests']} "
                f"TTFT p50={row['ttft_p50_ms']}ms p95={row['ttft_p95_ms']}ms p99={row['ttft_p99_ms']}ms "
                f"TPOT p50={row['tpot_p50_ms']}ms "
                f"tokens/s={row['tokens_per_s']} req/s={row['req_per_s']}",
                flush=True,
            )
            if row.get("first_error"):
                print("  first error:", row["first_error"], flush=True)
            if tracer is not None and getattr(args, "last_trace_id", None):
                print(f"  sample_trace_id={args.last_trace_id}", flush=True)

    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print(f"\n结果已写入 {args.out}")
    if trace_provider is not None:
        trace_provider.force_flush(30000)
        trace_provider.shutdown()
        print("client traces flushed", flush=True)


if __name__ == "__main__":
    asyncio.run(main())

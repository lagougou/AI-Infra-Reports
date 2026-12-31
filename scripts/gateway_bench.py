#!/usr/bin/env python3
"""aiohttp SSE benchmark for the FastAPI gateway /generate endpoint.

Use this to separate gateway performance from Locust client overhead:

  python3 gateway_bench.py \
    --url http://llm-gateway.llm.svc.cluster.local:8080/generate \
    --api-key local-demo-key \
    --concurrency 50 --requests-per-level 400 \
    --max-tokens 128 --prompt-chars 800 --out /tmp/gateway_bench_c50.csv
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import time
import uuid

import aiohttp


_BASE_PROMPT = (
    "在大模型推理服务中，Prefill 阶段负责一次性处理输入序列，Decode 阶段负责逐 token 生成。"
    "KV Cache 缓存注意力计算中的键值，避免重复计算；PagedAttention 用分页方式管理显存，"
    "Continuous Batching 让不同请求在同一个 batch 中动态进出。"
)


def build_prompt(chars: int) -> str:
    s = _BASE_PROMPT
    while len(s) < chars:
        s += _BASE_PROMPT
    return s[:chars] + "\n请用三句话总结上面的内容。"


def pct(values, p):
    if not values:
        return None
    s = sorted(values)
    k = max(0, min(len(s) - 1, int(round(p / 100.0 * (len(s) - 1)))))
    return s[k]


async def one_request(session, url, api_key, prompt, max_tokens, timeout):
    payload = {
        "prompt": prompt,
        "max_tokens": max_tokens,
        "temperature": 0.0,
        "stream": True,
    }
    headers = {"Content-Type": "application/json", "X-API-Key": api_key}
    t0 = time.perf_counter()
    ttft = None
    usage = {}
    n_delta = 0
    err = None
    try:
        async with session.post(
            url, json=payload, headers=headers,
            timeout=aiohttp.ClientTimeout(total=timeout),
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
                    if obj.get("type") == "delta":
                        if ttft is None:
                            ttft = time.perf_counter() - t0
                        n_delta += 1
                    elif obj.get("type") == "usage":
                        usage = obj.get("usage") or {}
                    elif obj.get("type") == "error":
                        err = str(obj.get("error"))[:200]
                        break
    except Exception as exc:  # noqa: BLE001
        err = repr(exc)
    t1 = time.perf_counter()
    if err:
        return {"ok": False, "error": err, "wall": t1 - t0}
    out_tokens = int(usage.get("completion_tokens") or n_delta)
    decode_time = t1 - (t0 + (ttft or 0.0))
    tpot = decode_time / (out_tokens - 1) if ttft is not None and out_tokens > 1 else 0.0
    return {
        "ok": True,
        "ttft": ttft or 0.0,
        "tpot": tpot,
        "e2e": t1 - t0,
        "out_tokens": out_tokens,
        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
    }


async def run_level(args, session, level, prompt, timeout):
    n = args.requests_per_level or max(level * 4, 8)
    sem = asyncio.Semaphore(level)

    async def worker():
        async with sem:
            content = f"[req-{uuid.uuid4().hex[:8]}] " + prompt if args.unique_prompt else prompt
            return await one_request(
                session, args.url, args.api_key, content, args.max_tokens, timeout
            )

    for _ in range(args.warmup):
        await one_request(session, args.url, args.api_key, prompt, args.max_tokens, timeout)
    t0 = time.perf_counter()
    results = await asyncio.gather(*[worker() for _ in range(n)])
    wall = time.perf_counter() - t0
    oks = [r for r in results if r["ok"]]
    errs = [r for r in results if not r["ok"]]
    ttfts = [r["ttft"] for r in oks]
    tpots = [r["tpot"] for r in oks if r["tpot"]]
    e2es = [r["e2e"] for r in oks]
    tokens = sum(r["out_tokens"] for r in oks)
    in_tokens = sum(r["prompt_tokens"] for r in oks)
    row = {
        "concurrency": level,
        "requests": n,
        "ok": len(oks),
        "err": len(errs),
        "ttft_p50_ms": round(pct(ttfts, 50) * 1000, 1) if ttfts else "",
        "ttft_p95_ms": round(pct(ttfts, 95) * 1000, 1) if ttfts else "",
        "ttft_p99_ms": round(pct(ttfts, 99) * 1000, 1) if ttfts else "",
        "tpot_p50_ms": round(pct(tpots, 50) * 1000, 1) if tpots else "",
        "tpot_p95_ms": round(pct(tpots, 95) * 1000, 1) if tpots else "",
        "e2e_p50_ms": round(pct(e2es, 50) * 1000, 1) if e2es else "",
        "e2e_p95_ms": round(pct(e2es, 95) * 1000, 1) if e2es else "",
        "req_per_s": round(len(oks) / wall, 2) if wall else "",
        "output_tokens": tokens,
        "tokens_per_s": round(tokens / wall, 1) if wall else "",
        "prompt_tokens_avg": round(in_tokens / len(oks), 1) if oks else "",
    }
    if errs:
        row["first_error"] = errs[0]["error"][:150]
    return row


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://llm-gateway.llm.svc.cluster.local:8080/generate")
    ap.add_argument("--api-key", default="local-demo-key")
    ap.add_argument("--concurrency", default="1,4,8,16,32,50")
    ap.add_argument("--requests-per-level", type=int, default=0)
    ap.add_argument("--max-tokens", type=int, default=128)
    ap.add_argument("--prompt-chars", type=int, default=800)
    ap.add_argument("--warmup", type=int, default=2)
    ap.add_argument("--timeout", type=float, default=300)
    ap.add_argument("--unique-prompt", action="store_true", default=True)
    ap.add_argument("--out", default="gateway_results.csv")
    args = ap.parse_args()
    prompt = build_prompt(args.prompt_chars)
    conn = aiohttp.TCPConnector(limit=0)
    async with aiohttp.ClientSession(connector=conn) as session:
        rows = []
        for level in [int(x) for x in args.concurrency.split(",")]:
            row = await run_level(args, session, level, prompt, args.timeout)
            rows.append(row)
            print(
                f"level={level:>3} ok={row['ok']}/{row['requests']} "
                f"TTFT p50={row['ttft_p50_ms']}ms p95={row['ttft_p95_ms']}ms "
                f"p99={row['ttft_p99_ms']}ms TPOT p50={row['tpot_p50_ms']}ms "
                f"tokens/s={row['tokens_per_s']} req/s={row['req_per_s']}",
                flush=True,
            )
            if row.get("first_error"):
                print("  first error:", row["first_error"], flush=True)
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print(f"\n结果已写入 {args.out}")


if __name__ == "__main__":
    asyncio.run(main())

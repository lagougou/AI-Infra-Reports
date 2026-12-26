#!/usr/bin/env python3
"""Summarize vLLM v0.26 `--enable-logging-iteration-details` logs.

Usage:
    python3 scripts/analyze_iteration_logs.py /root/autodl-tmp/logs/vllm_bt_*.log

For each log, prints:
  - non-empty iterations (context + generation tokens > 0)
  - share of pure-decode iterations (context tokens == 0)
  - median / max context tokens per iteration (only iterations with context tokens)
  - median generation tokens and median elapsed ms
"""
import re
import statistics
import sys
from pathlib import Path

ITER_RE = re.compile(
    r"Iteration\((\d+)\): (\d+) context requests, (\d+) context tokens, "
    r"(\d+) generation requests, (\d+) generation tokens, "
    r"iteration elapsed time: ([0-9.]+) ms"
)
BUDGET_RE = re.compile(r"max_num_batched_tokens[^0-9]{1,5}(\d+)")


def budget_of(path: Path, text: str):
    m = BUDGET_RE.search(text)
    if m:
        return int(m.group(1))
    m = re.search(r"bt(\d+)", path.name)
    if m:
        return int(m.group(1))
    return None


def summarize(path: Path):
    text = path.read_text(errors="ignore")
    iters = []
    for m in ITER_RE.finditer(text):
        if "(dummy)" in m.group(0):
            continue
        _, ctx_req, ctx_tok, gen_req, gen_tok, ms = m.groups()
        ctx_req, ctx_tok = int(ctx_req), int(ctx_tok)
        gen_req, gen_tok = int(gen_req), int(gen_tok)
        if ctx_tok + gen_tok == 0:
            continue
        iters.append((ctx_req, ctx_tok, gen_req, gen_tok, float(ms)))

    budget = budget_of(path, text)
    if not iters:
        print(f"{path.name}\tbudget={budget}\tNO iteration-details lines "
              f"(was --enable-logging-iteration-details set?)")
        return None

    n = len(iters)
    ctx_iters = [x for x in iters if x[1] > 0]
    pure_decode = [x for x in iters if x[1] == 0 and x[3] > 0]
    ctx_toks = [x[1] for x in ctx_iters]
    gen_toks = [x[3] for x in iters]
    elapsed = [x[4] for x in iters]
    multi_ctx = [x for x in ctx_iters if x[0] >= 2]

    def med(v):
        return statistics.median(v) if v else 0

    row = {
        "budget": budget,
        "iters": n,
        "pct_pure_decode": 100.0 * len(pure_decode) / n,
        "pct_ctx": 100.0 * len(ctx_iters) / n,
        "med_ctx_tokens": med(ctx_toks),
        "max_ctx_tokens": max(ctx_toks) if ctx_toks else 0,
        "pct_ctx_req_ge2": 100.0 * len(multi_ctx) / len(ctx_iters) if ctx_iters else 0.0,
        "med_gen_tokens": med(gen_toks),
        "med_iter_ms": med(elapsed),
        "max_iter_ms": max(elapsed),
    }
    print(f"{path.name}\tbudget={budget}\titers={n}\t"
          f"pure_decode={row['pct_pure_decode']:.1f}%\t"
          f"with_ctx={row['pct_ctx']:.1f}%\t"
          f"ctx_tok_med={row['med_ctx_tokens']:.0f}\tctx_tok_max={row['max_ctx_tokens']}\t"
          f"ctx_reqs>=2={row['pct_ctx_req_ge2']:.1f}%\t"
          f"gen_tok_med={row['med_gen_tokens']:.1f}\t"
          f"iter_ms_med={row['med_iter_ms']:.2f}\titer_ms_max={row['max_iter_ms']:.1f}")
    return row


def main():
    paths = [Path(p) for p in sys.argv[1:]]
    if not paths:
        print(__doc__)
        sys.exit(1)
    rows = []
    for p in paths:
        r = summarize(p)
        if r:
            rows.append(r)
    if len(rows) > 1:
        print("\nSorted by budget:")
        for r in sorted(rows, key=lambda x: (x["budget"] is None, x["budget"])):
            print(f"  budget={r['budget']}: iters={r['iters']}, "
                  f"pure_decode={r['pct_pure_decode']:.1f}%, "
                  f"ctx_tok_med={r['med_ctx_tokens']:.0f}, "
                  f"gen_tok_med={r['med_gen_tokens']:.1f}, "
                  f"iter_ms_med={r['med_iter_ms']:.2f}")


if __name__ == "__main__":
    main()

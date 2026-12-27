#!/usr/bin/env python3
"""Summarize vLLM v0.26 `--enable-logging-iteration-details` logs.

Usage:
    python3 scripts/analyze_iteration_logs.py /root/autodl-tmp/logs/vllm_bt_*.log

For each log, prints one line plus a second line with run-length stats:
  - iterations with context or generation tokens
  - share of pure-decode iterations (context tokens == 0)
  - pure-decode share weighted by generation tokens
  - median/max context tokens (only iterations with context tokens)
  - consecutive pure-decode / context-step run lengths
  - median generation tokens and iteration elapsed ms

Caveat: logger's `iteration elapsed time` is not full GPU step wall time
(it is ~4 ms in practice, while TPOT is ~55 ms); use it only for comparison.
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
    return int(m.group(1)) if m else None


def run_lengths(flags):
    lengths, cur = [], 0
    for f in flags:
        if f:
            cur += 1
        elif cur:
            lengths.append(cur)
            cur = 0
    if cur:
        lengths.append(cur)
    return lengths


def q(values, p):
    if not values:
        return 0
    s = sorted(values)
    k = min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))
    return s[k]


def strip_warmup(iters):
    """Drop the bench's leading warmup iterations.

    `bench.py` sends args.warmup (default 2) sequential single requests before
    the measured run. They share the un-prefixed prompt (424 tokens), so each
    appears as one 424-token context iteration followed by one-token decode
    iterations. The measured requests carry a random prefix (~435 tokens).
    Skip until the first iteration that is not part of that single-request
    pattern: a different context token count, >1 context request, or >1
    generation token.
    """
    ref = next((x[1] for x in iters if x[1] > 0), None)
    if ref is None:
        return iters, 0
    # Warmup #2 shares the same prompt as warmup #1, so prefix caching can hit
    # and its first context step has far fewer than `ref` tokens. Therefore do
    # NOT cut on "ctx_tok != ref"; cut only at the first multi-request step
    # (measured run has 192 concurrent requests) or a larger-than-warmup prompt.
    for i, x in enumerate(iters):
        if x[0] > 1 or x[3] > 1 or x[1] > ref:
            return iters[i:], i
    return iters, 0


def summarize(path: Path, include_warmup=False):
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

    if not include_warmup:
        all_n = len(iters)
        iters, skipped = strip_warmup(iters)
        if skipped:
            print(f"[warmup] {path.name}: skipped {skipped}/{all_n} leading iterations",
                  file=sys.stderr)

    budget = budget_of(path, text)
    if not iters:
        print(f"{path.name}\tbudget={budget}\tNO iteration-details lines "
              f"(was --enable-logging-iteration-details set?)")
        return None

    n = len(iters)
    pure = [x for x in iters if x[1] == 0 and x[3] > 0]
    ctx = [x for x in iters if x[1] > 0]
    mixed = [x for x in ctx if x[3] > 0]
    ctx_only = [x for x in ctx if x[3] == 0]
    total_gen = sum(x[3] for x in iters)
    pure_gen_share = 100.0 * sum(x[3] for x in pure) / total_gen if total_gen else 0.0

    pure_runs = run_lengths([x[1] == 0 and x[3] > 0 for x in iters])
    ctx_runs = run_lengths([x[1] > 0 for x in iters])

    gen_pure = [x[3] for x in pure]
    gen_ctx = [x[3] for x in ctx]
    gen_toks = [x[3] for x in iters]
    elapsed = [x[4] for x in iters]
    ctx_toks = [x[1] for x in ctx]
    multi_ctx = [x for x in ctx if x[0] >= 2]

    def med(v):
        return statistics.median(v) if v else 0

    row = {
        "budget": budget,
        "iters": n,
        "pct_pure_decode": 100.0 * len(pure) / n,
        "pct_pure_gen_tokens": pure_gen_share,
        "pct_ctx": 100.0 * len(ctx) / n,
        "pct_ctx_only": 100.0 * len(ctx_only) / n,
        "med_ctx_tokens": med(ctx_toks),
        "max_ctx_tokens": max(ctx_toks) if ctx_toks else 0,
        "med_ctx_reqs": med([x[0] for x in ctx]),
        "pct_ctx_req_ge2": 100.0 * len(multi_ctx) / len(ctx) if ctx else 0.0,
        "med_gen_tokens": med(gen_toks),
        "gen_tok_pure_med": med(gen_pure),
        "gen_tok_ctx_med": med(gen_ctx),
        "pure_run_med": med(pure_runs),
        "pure_run_p90": q(pure_runs, 90),
        "pure_run_max": max(pure_runs) if pure_runs else 0,
        "ctx_run_med": med(ctx_runs),
        "ctx_run_max": max(ctx_runs) if ctx_runs else 0,
        "med_iter_ms": med(elapsed),
        "max_iter_ms": max(elapsed),
    }
    print(
        f"{path.name}\tbudget={budget}\titers={n}\t"
        f"pure_iter={row['pct_pure_decode']:.1f}%\tpure_gen_tok={row['pct_pure_gen_tokens']:.1f}%\t"
        f"ctx_iter={row['pct_ctx']:.1f}%\tctx_only={row['pct_ctx_only']:.1f}%\t"
        f"ctx_tok_med={row['med_ctx_tokens']:.0f}\tctx_tok_max={row['max_ctx_tokens']}\t"
        f"ctx_req_med={row['med_ctx_reqs']:.1f}\tctx_reqs>=2={row['pct_ctx_req_ge2']:.1f}%\t"
        f"gen_tok_med={row['med_gen_tokens']:.1f}\tgen_tok_pure_med={row['gen_tok_pure_med']:.1f}\t"
        f"gen_tok_ctx_med={row['gen_tok_ctx_med']:.1f}\t"
        f"pure_run_med={row['pure_run_med']:.0f}\tpure_run_p90={row['pure_run_p90']:.0f}\t"
        f"pure_run_max={row['pure_run_max']}\tctx_run_med={row['ctx_run_med']:.0f}\t"
        f"ctx_run_max={row['ctx_run_max']}\t"
        f"iter_ms_med={row['med_iter_ms']:.2f}\titer_ms_max={row['max_iter_ms']:.1f}"
    )
    return row


def main():
    include_warmup = "--include-warmup" in sys.argv[1:]
    paths = [Path(p) for p in sys.argv[1:] if not p.startswith("--")]
    if not paths:
        print(__doc__)
        sys.exit(1)
    rows = []
    for p in paths:
        r = summarize(p, include_warmup=include_warmup)
        if r:
            rows.append(r)
    if len(rows) > 1:
        print("\nSorted by budget:")
        for r in sorted(rows, key=lambda x: (x["budget"] is None, x["budget"])):
            print(f"  budget={r['budget']}: iters={r['iters']}, "
                  f"pure_iter={r['pct_pure_decode']:.1f}%, pure_gen_tok={r['pct_pure_gen_tokens']:.1f}%, "
                  f"ctx_tok_med={r['med_ctx_tokens']:.0f}, gen_tok_med={r['med_gen_tokens']:.1f}, "
                  f"pure_run_med={r['pure_run_med']:.0f}, pure_run_p90={r['pure_run_p90']:.0f}, "
                  f"iter_ms_med={r['med_iter_ms']:.2f}")


if __name__ == "__main__":
    main()

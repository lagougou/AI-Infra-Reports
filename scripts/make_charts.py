#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从 data/*.csv 生成文章用图表（PNG，仅依赖 Pillow）
"""
import csv
import math
import os

from PIL import Image, ImageDraw, ImageFont

FONT = "/System/Library/Fonts/Supplemental/Arial.ttf"
FONT_B = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"

PALETTE = ["#1f77b4", "#d62728", "#2ca02c", "#ff7f0e", "#9467bd"]


def font(size, bold=False):
    return ImageFont.truetype(FONT_B if bold else FONT, size)


def load_csv(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def nice_ceil(v):
    if v <= 0:
        return 1
    e = 10 ** math.floor(math.log10(v))
    for m in (1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if m * e >= v:
            return m * e
    return 10 * e


def draw_line(out, title, x_label, x_ticks, series, logx=False, ymax=None):
    W, H = 1020, 620
    L, R, T, B = 95, 70, 115, 75
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    f_title = font(21, True)
    f_tick = font(13)
    f_leg = font(14)

    if logx:
        xmin = math.log2(min(x_ticks))
        xmax = math.log2(max(x_ticks))
        tx = [math.log2(v) for v in x_ticks]
        tx_vals = [xmin, xmax]
        conv = lambda v: math.log2(v)
    else:
        xmin, xmax = min(x_ticks), max(x_ticks)
        tx = list(x_ticks)
        conv = lambda v: v

    all_y = [y for s in series for y in s["ys"]]
    top = nice_ceil((max(all_y) if ymax is None else ymax) * 1.08)

    pw = W - L - R
    ph = H - T - B

    def px(x):
        return L + (x - xmin) / (xmax - xmin) * pw

    def py(y):
        return T + (1 - y / top) * ph

    # 网格 + y 轴刻度
    for i in range(5 + 1):
        yv = top * i / 5
        yy = py(yv)
        d.line([(L, yy), (L + pw, yy)], fill="#e6e6e6")
        lab = f"{yv:.0f}" if top >= 100 else f"{yv:.1f}".rstrip("0").rstrip(".")
        d.text((L - 12 - d.textlength(lab, font=f_tick), yy - 9), lab, font=f_tick, fill="#333333")

    # 坐标轴
    d.line([(L, T), (L, T + ph)], fill="#333333", width=2)
    d.line([(L, T + ph), (L + pw, T + ph)], fill="#333333", width=2)

    # x 轴刻度
    for v, p in zip(x_ticks, tx):
        xx = px(p)
        d.line([(xx, T + ph), (xx, T + ph + 6)], fill="#333333", width=2)
        lab = str(v)
        d.text((xx - d.textlength(lab, font=f_tick) / 2, T + ph + 10), lab, font=f_tick, fill="#333333")

    # 曲线
    for i, s in enumerate(series):
        pts = [(px(conv(x)), py(y)) for x, y in zip(s["xs"], s["ys"])]
        color = s.get("color", PALETTE[i % len(PALETTE)])
        d.line(pts, fill=color, width=3, joint="curve")
        for x, y in pts:
            d.ellipse([x - 5, y - 5, x + 5, y + 5], fill=color, outline="white", width=1)

    # 标题
    tw = d.textlength(title, font=f_title)
    d.text(((W - tw) / 2, 12), title, font=f_title, fill="#111111")

    # 图例（顶部左对齐）
    lx = L
    for i, s in enumerate(series):
        color = s.get("color", PALETTE[i % len(PALETTE)])
        ly = 62
        d.line([(lx, ly + 9), (lx + 34, ly + 9)], fill=color, width=4)
        d.ellipse([lx + 12, ly + 4, lx + 22, ly + 14], fill=color)
        d.text((lx + 42, ly), s["name"], font=f_leg, fill="#222222")
        lx += 42 + d.textlength(s["name"], font=f_leg) + 34

    # x 轴标题
    tw = d.textlength(x_label, font=font(15))
    d.text(((W - tw) / 2, H - 34), x_label, font=font(15), fill="#222222")

    img.save(out)
    print("saved", out)


def draw_bars(out, title, labels, values, colors, value_fmt="{:.3f}", ymax=None):
    W, H = 1020, 560
    L, R, T, B = 95, 70, 120, 95
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    f_title = font(21, True)
    f_tick = font(13)

    top = nice_ceil((max(values) if ymax is None else ymax) * 1.15)
    pw = W - L - R
    ph = H - T - B

    def py(y):
        return T + (1 - y / top) * ph

    for i in range(5 + 1):
        yv = top * i / 5
        yy = py(yv)
        d.line([(L, yy), (L + pw, yy)], fill="#e6e6e6")
        lab = f"{yv:.0f}" if top >= 100 else f"{yv:.2f}".rstrip("0").rstrip(".")
        d.text((L - 12 - d.textlength(lab, font=f_tick), yy - 9), lab, font=f_tick, fill="#333333")

    d.line([(L, T), (L, T + ph)], fill="#333333", width=2)
    d.line([(L, T + ph), (L + pw, T + ph)], fill="#333333", width=2)

    n = len(values)
    slot = pw / n
    bw = min(90, slot * 0.5)
    for i, (lab, val) in enumerate(zip(labels, values)):
        cx = L + slot * (i + 0.5)
        x0, x1 = cx - bw / 2, cx + bw / 2
        y0 = py(val)
        d.rectangle([x0, y0, x1, T + ph], fill=colors[i % len(colors)])
        t = value_fmt.format(val)
        d.text((cx - d.textlength(t, font=f_tick) / 2, y0 - 20), t, font=f_tick, fill="#222222")
        # 标签
        lines = lab.split("\n")
        for j, ln in enumerate(lines):
            d.text((cx - d.textlength(ln, font=f_tick) / 2, T + ph + 12 + j * 18), ln, font=f_tick, fill="#222222")

    tw = d.textlength(title, font=f_title)
    d.text(((W - tw) / 2, 14), title, font=f_title, fill="#111111")
    img.save(out)
    print("saved", out)


def main():
    os.makedirs("charts", exist_ok=True)

    # 1) FP16 共享 prompt 吞吐
    rows = load_csv("data/sweep_fp16_shared.csv")
    xs = [int(r["concurrency"]) for r in rows]
    ys = [float(r["tokens_per_s"]) for r in rows]
    draw_line(
        "charts/fig1_throughput_shared.png",
        "Throughput vs Concurrency — Qwen2.5-3B FP16, shared prompt",
        "Concurrency (log2 scale)",
        xs,
        [{"name": "output tokens/s", "xs": xs, "ys": ys}],
        logx=True,
    )

    # 2) TTFT p50/p99
    p50 = [float(r["ttft_p50_ms"]) for r in rows]
    p99 = [float(r["ttft_p99_ms"]) for r in rows]
    draw_line(
        "charts/fig2_ttft_shared.png",
        "TTFT vs Concurrency — FP16, shared prompt",
        "Concurrency (log2 scale)",
        xs,
        [
            {"name": "TTFT p50 (ms)", "xs": xs, "ys": p50},
            {"name": "TTFT p99 (ms)", "xs": xs, "ys": p99},
        ],
        logx=True,
    )

    # 3) TPOT
    tpot = [float(r["tpot_p50_ms"]) for r in rows]
    draw_line(
        "charts/fig3_tpot_shared.png",
        "TPOT p50 vs Concurrency — FP16, shared prompt",
        "Concurrency (log2 scale)",
        xs,
        [{"name": "TPOT p50 (ms)", "xs": xs, "ys": tpot}],
        logx=True,
    )

    # 4) 唯一 prompt：FP16 vs AWQ 吞吐
    rows = load_csv("data/unique_prompt_compare.csv")
    series = []
    for model in ["FP16", "AWQ"]:
        sub = [r for r in rows if r["model"] == model]
        series.append({
            "name": model,
            "xs": [int(r["concurrency"]) for r in sub],
            "ys": [float(r["tokens_per_s"]) for r in sub],
        })
    draw_line(
        "charts/fig4_unique_compare.png",
        "Unique-prompt workload: throughput (FP16 vs AWQ)",
        "Concurrency",
        [64, 128, 192],
        series,
    )

    # 5) 成本对比
    rows = load_csv("data/cost.csv")
    labels = [r["scenario"].replace("_", "\n") for r in rows]
    vals = [float(r["cost_per_million_tokens"]) for r in rows]
    draw_bars(
        "charts/fig5_cost.png",
        "Cost per 1M output tokens (CNY)",
        labels,
        vals,
        [PALETTE[0], PALETTE[0], PALETTE[1], PALETTE[3]],
        value_fmt="{:.3f}",
    )

    # 6) KV 容量
    rows = load_csv("data/kv_capacity.csv")
    labels = [r["model"] for r in rows]
    vals = [float(r["kv_tokens"]) for r in rows]
    draw_bars(
        "charts/fig6_kv_capacity.png",
        "KV cache capacity (tokens)",
        labels,
        vals,
        [PALETTE[0], PALETTE[2]],
        value_fmt="{:.0f}",
    )

    # 7) max_num_batched_tokens 扫描（唯一 prompt，c=192；粗扫 + 细扫，两个 session）
    rows = load_csv("data/batched_tokens_all_summary.csv")
    bxs = [int(r["budget"]) for r in rows]
    draw_line(
        "charts/fig7_budget_throughput.png",
        "Throughput vs max_num_batched_tokens — unique prompt, c=192 (2 sessions)",
        "max_num_batched_tokens (log2 scale)",
        bxs,
        [{"name": "output tokens/s",
          "xs": bxs,
          "ys": [float(r["tokens_per_s"]) for r in rows]}],
        logx=True,
    )
    draw_line(
        "charts/fig8_budget_ttft.png",
        "TTFT vs max_num_batched_tokens (2 sessions)",
        "max_num_batched_tokens (log2 scale)",
        bxs,
        [
            {"name": "TTFT p50 (ms)", "xs": bxs, "ys": [float(r["ttft_p50_ms"]) for r in rows]},
            {"name": "TTFT p99 (ms)", "xs": bxs, "ys": [float(r["ttft_p99_ms"]) for r in rows]},
        ],
        logx=True,
    )
    draw_line(
        "charts/fig9_budget_tpot_itl.png",
        "TPOT / ITL vs max_num_batched_tokens (2 sessions)",
        "max_num_batched_tokens (log2 scale)",
        bxs,
        [
            {"name": "TPOT p50 (ms)", "xs": bxs, "ys": [float(r["tpot_p50_ms"]) for r in rows]},
            {"name": "TPOT p99 (ms)", "xs": bxs, "ys": [float(r["tpot_p99_ms"]) for r in rows]},
            {"name": "ITL p50 (ms)", "xs": bxs, "ys": [float(r["itl_p50_ms"]) for r in rows]},
            {"name": "ITL p99 (ms)", "xs": bxs, "ys": [float(r["itl_p99_ms"]) for r in rows]},
        ],
        logx=True,
    )

    # 8) 断崖加密扫描（1536–2048，unique prompt，c=192）
    rows = load_csv("data/batched_tokens_cliff_summary.csv")
    bxs = [int(r["budget"]) for r in rows]
    draw_line(
        "charts/fig10_budget_cliff_itl.png",
        "ITL / TPOT across the 1536–2048 transition — unique prompt, c=192",
        "max_num_batched_tokens (linear scale)",
        bxs,
        [
            {"name": "ITL p50 (ms)", "xs": bxs, "ys": [float(r["itl_p50_ms"]) for r in rows]},
            {"name": "ITL p99 (ms)", "xs": bxs, "ys": [float(r["itl_p99_ms"]) for r in rows]},
            {"name": "TPOT p50 (ms)", "xs": bxs, "ys": [float(r["tpot_p50_ms"]) for r in rows]},
        ],
    )
    draw_line(
        "charts/fig11_budget_cliff_throughput.png",
        "Throughput across the 1536–2048 transition — unique prompt, c=192",
        "max_num_batched_tokens (linear scale)",
        bxs,
        [{"name": "output tokens/s",
          "xs": bxs,
          "ys": [float(r["tokens_per_s"]) for r in rows]}],
    )


if __name__ == "__main__":
    main()

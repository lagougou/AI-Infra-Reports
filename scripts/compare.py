#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
合并两个 eval.py 的结果，输出 Markdown 对比表

用法:
  python compare.py eval_fp16.json eval_awq.json --labels FP16 AWQ
"""
import argparse
import json


def esc(s, n=160):
    s = (s or "").replace("\n", " ").replace("|", "\\|").strip()
    s = s.replace("```", "`")
    return s if len(s) <= n else s[:n] + "…"


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs=2)
    ap.add_argument("--labels", nargs=2, default=None)
    ap.add_argument("--out", default="compare.md")
    args = ap.parse_args()

    a, b = load(args.files[0]), load(args.files[1])
    la, lb = (args.labels or [a["model"], b["model"]])[:2]

    by_id_a = {r["id"]: r for r in a["results"]}
    by_id_b = {r["id"]: r for r in b["results"]}
    ids = sorted(set(by_id_a) | set(by_id_b))

    lines = []
    lines.append("| # | 类别 | 问题 | %s 回答 | %s 通过 | %s 回答 | %s 通过 |" % (la, la, lb, lb))
    lines.append("|---|---|---|---|---|---|---|")
    only_one = []
    both_wrong = []
    cat_diff = {}
    for i in ids:
        ra, rb = by_id_a.get(i), by_id_b.get(i)
        ca = ra["category"] if ra else "-"
        cat = ca
        pa, pb = ra["pass"], rb["pass"]
        if pa != pb:
            only_one.append((i, cat, pa, pb))
        if not pa and not pb:
            both_wrong.append((i, cat))
        d = cat_diff.setdefault(cat, {"differ": 0, "n": 0})
        d["n"] += 1
        d["differ"] += 1 if pa != pb else 0
        lines.append(
            "| %s | %s | %s | %s | %s | %s | %s |"
            % (
                i,
                cat,
                esc(ra["prompt"] if ra else rb["prompt"], 60),
                esc(ra["answer"] if ra else ""),
                "✅" if pa else "❌",
                esc(rb["answer"] if rb else ""),
                "✅" if pb else "❌",
            )
        )

    # 回答完全一致的比例
    same = sum(
        1
        for i in ids
        if by_id_a.get(i)
        and by_id_b.get(i)
        and by_id_a[i]["answer"].strip() == by_id_b[i]["answer"].strip()
    )
    len_a = [len(r["answer"].strip()) for r in a["results"]]
    len_b = [len(r["answer"].strip()) for r in b["results"]]
    avg = lambda xs: sum(xs) / len(xs) if xs else 0  # noqa: E731

    print("\n".join(lines))
    print()
    print("| 指标 | %s | %s |" % (la, lb))
    print("|---|---|---|")
    print("| 通过率 | %d/%d (%.0f%%) | %d/%d (%.0f%%) |" % (
        a["pass"], a["total"], 100 * a["pass"] / a["total"],
        b["pass"], b["total"], 100 * b["pass"] / b["total"]))
    print("| 平均回答长度(字符) | %.1f | %.1f |" % (avg(len_a), avg(len_b)))
    print("| 完全相同的回答 | %d/%d | — |" % (same, len(ids)))
    print("| 仅一方通过 | %d 题 | — |" % len(only_one))
    print("| 都答错 | %d 题 | — |" % len(both_wrong))

    print("\n## 差异题")
    if only_one:
        for i, cat, pa, pb in only_one:
            print(f"- 第{i}题 [{cat}]：{la} {'通过' if pa else '未通过'}，{lb} {'通过' if pb else '未通过'}")
    else:
        print("- 无（两模型通过情况完全一致）")
    if both_wrong:
        print("\n## 都答错的题（评测集或模型能力问题）")
        for i, cat in both_wrong:
            print(f"- 第{i}题 [{cat}]")

    with open(args.out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"\n表格已写入 {args.out}")


if __name__ == "__main__":
    main()

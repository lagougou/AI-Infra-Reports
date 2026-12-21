#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
质量对比评测脚本（OpenAI 兼容接口）

用法:
  # 服务端跑哪个模型就评哪个，先跑 FP16 再跑 AWQ
  python eval.py --model Qwen2.5-3B     --out eval_fp16.json
  python eval.py --model Qwen2.5-3B-AWQ --out eval_awq.json

  # 不指定 --model 时自动取 /v1/models 里的第一个
  python eval.py --out eval_fp16.json

评测集在 evalset.json，含 20 道自动判分的题目。
"""
import argparse
import json
import re
import sys
import time
import urllib.request


def http_get_json(url, timeout=10):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def http_post_json(url, payload, timeout=120):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


CJK_RE = re.compile(r"[\u4e00-\u9fff]")
NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


def _strip_fences(s):
    s = s.strip()
    s = re.sub(r"^```(?:json|JSON)?", "", s).strip()
    s = re.sub(r"```$", "", s).strip()
    return s


def grade(item, text):
    c = item["check"]
    t = (text or "").strip()
    typ = c["type"]

    if typ == "numeric":
        nums = NUM_RE.findall(t.replace(",", ""))
        return any(abs(float(n) - float(c["value"])) < 1e-6 for n in nums)

    if typ == "contains":
        return any(k in t for k in c["keywords"])

    if typ == "contains_all":
        return all(k in t for k in c["keywords"])

    if typ == "regex":
        return re.search(c["pattern"], t) is not None

    if typ == "json_object":
        s = _strip_fences(t)
        try:
            obj = json.loads(s)
        except Exception:  # noqa: BLE001
            return False
        if not isinstance(obj, dict):
            return False
        name = str(obj.get("name", "")).lower()
        year = obj.get("year")
        try:
            year_ok = int(year) == int(c["year"])
        except Exception:  # noqa: BLE001
            year_ok = False
        return name == str(c["name"]).lower() and year_ok

    if typ == "count_items":
        parts = re.split(r"[,，、;；\n]", t)
        items = []
        for p in parts:
            p = re.sub(r"^\s*\d+[.、)）]\s*", "", p).strip()
            if p:
                items.append(p)
        return len(items) >= int(c["count"])

    if typ == "max_chars":
        n = len(re.sub(r"\s", "", t))
        return n <= int(c["max"]) and any(k in t for k in c["keywords"])

    if typ == "english_numeric":
        if CJK_RE.search(t):
            return False
        nums = NUM_RE.findall(t)
        return any(abs(float(n) - float(c["value"])) < 1e-6 for n in nums)

    raise ValueError(f"unknown check type: {typ}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000/v1")
    ap.add_argument("--model", default="", help="缺省自动取第一个可用模型")
    ap.add_argument("--evalset", default="evalset.json")
    ap.add_argument("--out", default="eval_result.json")
    ap.add_argument("--max-tokens", type=int, default=256)
    ap.add_argument("--timeout", type=float, default=120)
    args = ap.parse_args()

    with open(args.evalset, encoding="utf-8") as f:
        items = json.load(f)

    # 确定模型名
    model = args.model
    if not model:
        try:
            data = http_get_json(args.base.rstrip("/") + "/models")
            model = data["data"][0]["id"]
            print(f"[auto] 使用模型: {model}")
        except Exception as e:  # noqa: BLE001
            print(f"无法获取模型列表: {e}", file=sys.stderr)
            sys.exit(1)

    results = []
    cat_stat = {}
    n_pass = 0
    t_all = time.time()

    for item in items:
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": item["prompt"]}],
            "max_tokens": args.max_tokens,
            "temperature": 0.0,
        }
        t0 = time.time()
        try:
            resp = http_post_json(
                args.base.rstrip("/") + "/chat/completions", payload, args.timeout
            )
            dt = time.time() - t0
            text = resp["choices"][0]["message"]["content"] or ""
            usage = resp.get("usage") or {}
            err = ""
        except Exception as e:  # noqa: BLE001
            dt = time.time() - t0
            text = ""
            usage = {}
            err = repr(e)
        ok = grade(item, text) if not err else False
        n_pass += 1 if ok else 0
        cat = item["category"]
        c = cat_stat.setdefault(cat, {"n": 0, "pass": 0})
        c["n"] += 1
        c["pass"] += 1 if ok else 0

        results.append(
            {
                "id": item["id"],
                "category": cat,
                "prompt": item["prompt"],
                "answer": text,
                "pass": ok,
                "latency_s": round(dt, 3),
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "error": err,
            }
        )
        print(
            f"[{item['id']:>2}] {'PASS' if ok else 'FAIL'} {cat:<6} "
            f"len={len(text.replace(chr(10), ' ')):<4} {text.replace(chr(10), ' ')[:60]}",
            flush=True,
        )

    total = len(items)
    print("\n" + "=" * 60)
    print(f"模型: {model}    通过: {n_pass}/{total} ({100*n_pass/total:.1f}%)")
    for cat, v in cat_stat.items():
        print(f"  {cat:<8} {v['pass']}/{v['n']}")
    print(f"总耗时: {time.time()-t_all:.1f}s")

    out = {
        "model": model,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "pass": n_pass,
        "total": total,
        "results": results,
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\n结果已写入 {args.out}")


if __name__ == "__main__":
    main()

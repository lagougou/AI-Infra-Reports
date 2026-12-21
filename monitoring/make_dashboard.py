#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 Grafana 面板 JSON（只需标准库）。在 monitoring/ 目录下运行。"""
import json
import os

PANELS = [
    ("Request rate (QPS)", [("sum(rate(vllm:request_success_total[1m]))", "QPS")], "reqps",
     "压测吞吐：每秒完成请求数"),
    ("Output tokens/s", [("sum(rate(vllm:generation_tokens_total[1m]))", "tokens/s")], "short",
     "decode 阶段输出 token 速率"),
    ("Prompt tokens/s", [("sum(rate(vllm:prompt_tokens_total[1m]))", "prompt tokens/s")], "short",
     "prefill 输入 token 速率"),
    ("Requests: running / waiting",
     [("sum(vllm:num_requests_running)", "running"),
      ("sum(vllm:num_requests_waiting)", "waiting")], "short",
     "运行中 / 排队中的请求数；排队增长是容量不足的早期信号"),
    ("KV cache usage", [("vllm:kv_cache_usage_perc * 100", "KV usage %")], "percent",
     "KV cache 使用率；>90% 时 vLLM 可能开始抢占重算"),
    ("Preemptions / s",
     [("sum(rate(vllm:num_preemptions_total[1m]))", "preemptions/s")], "short",
     "每秒抢占次数；非 0 说明 KV 压力导致请求被抢占重算"),
    ("Prefix cache hit rate",
     [("sum(rate(vllm:prefix_cache_hits_total[1m])) / clamp_min(sum(rate(vllm:prefix_cache_queries_total[1m])), 1e-9) * 100", "hit rate %")],
     "percent", "前缀缓存命中率；共享 prompt 场景应接近 100%"),
    ("TTFT (ms)",
     [("histogram_quantile(0.5, sum by (le) (rate(vllm:time_to_first_token_seconds_bucket[1m]))) * 1000", "p50"),
      ("histogram_quantile(0.99, sum by (le) (rate(vllm:time_to_first_token_seconds_bucket[1m]))) * 1000", "p99")],
     "ms", "首 token 延迟：排队 + prefill"),
    ("TPOT (ms)",
     [("histogram_quantile(0.5, sum by (le) (rate(vllm:request_time_per_output_token_seconds_bucket[1m]))) * 1000", "p50"),
      ("histogram_quantile(0.99, sum by (le) (rate(vllm:request_time_per_output_token_seconds_bucket[1m]))) * 1000", "p99")],
     "ms", "每请求平均 TPOT（decode 速度）"),
    ("Inter-token latency (ms)",
     [("histogram_quantile(0.5, sum by (le) (rate(vllm:inter_token_latency_seconds_bucket[1m]))) * 1000", "p50"),
      ("histogram_quantile(0.99, sum by (le) (rate(vllm:inter_token_latency_seconds_bucket[1m]))) * 1000", "p99")],
     "ms", "逐 token 间隔（ITL）；prefill 抢占会造成长尾毛刺"),
    ("E2E latency (ms)",
     [("histogram_quantile(0.5, sum by (le) (rate(vllm:e2e_request_latency_seconds_bucket[1m]))) * 1000", "p50"),
      ("histogram_quantile(0.99, sum by (le) (rate(vllm:e2e_request_latency_seconds_bucket[1m]))) * 1000", "p99")],
     "ms", "端到端延迟"),
    ("Queue time (ms)",
     [("histogram_quantile(0.5, sum by (le) (rate(vllm:request_queue_time_seconds_bucket[1m]))) * 1000", "p50"),
      ("histogram_quantile(0.99, sum by (le) (rate(vllm:request_queue_time_seconds_bucket[1m]))) * 1000", "p99")],
     "ms", "排队时间；TTFT 上升时用来区分是排队还是 prefill 变慢"),
    ("Prefill / Decode time (ms)",
     [("histogram_quantile(0.5, sum by (le) (rate(vllm:request_prefill_time_seconds_bucket[1m]))) * 1000", "prefill p50"),
      ("histogram_quantile(0.5, sum by (le) (rate(vllm:request_decode_time_seconds_bucket[1m]))) * 1000", "decode p50")],
     "ms", "把请求耗时拆成 prefill 与 decode 两段（p50）"),
    ("GPU utilization", [("gpu_utilization_percent", "util %")], "percent",
     "GPU 利用率（来自 nvidia-smi exporter）"),
    ("GPU memory",
     [("gpu_memory_used_bytes", "used"), ("gpu_memory_total_bytes", "total")], "bytes",
     "显存占用：vLLM 会预分配 KV 池，所以几乎不随负载变化"),
    ("GPU power", [("gpu_power_draw_watts", "power W")], "watt",
     "功耗；接近 TDP（4090D 约 425W）说明 GPU 侧接近饱和"),
    ("GPU temperature", [("gpu_temperature_celsius", "temp C")], "celsius", "GPU 温度"),
    ("GPU SM clock", [("gpu_sm_clock_mhz", "SM clock MHz")], "short",
     "SM 频率；满载时下降说明撞到功耗/温度墙"),
]


def main():
    panels = []
    for i, (title, targets, unit, desc) in enumerate(PANELS):
        x = 0 if i % 2 == 0 else 12
        y = (i // 2) * 8
        tlist = []
        for j, (expr, legend) in enumerate(targets):
            tlist.append({
                "refId": chr(ord("A") + j),
                "expr": expr,
                "legendFormat": legend,
            })
        panels.append({
            "id": i + 1,
            "type": "timeseries",
            "title": title,
            "description": desc,
            "gridPos": {"h": 8, "w": 12, "x": x, "y": y},
            "datasource": {"type": "prometheus", "uid": "prometheus"},
            "targets": tlist,
            "fieldConfig": {
                "defaults": {
                    "unit": unit,
                    "custom": {"drawStyle": "line", "lineWidth": 1,
                               "fillOpacity": 8, "showPoints": "never"},
                },
                "overrides": [],
            },
            "options": {
                "legend": {"displayMode": "list", "placement": "bottom"},
                "tooltip": {"mode": "multi", "sort": "none"},
            },
        })

    dash = {
        "annotations": {"list": []},
        "editable": True,
        "fiscalYearStartMonth": 0,
        "graphTooltip": 0,
        "id": None,
        "links": [],
        "panels": panels,
        "refresh": "5s",
        "schemaVersion": 39,
        "tags": ["llm", "vllm", "sre"],
        "templating": {"list": []},
        "time": {"from": "now-15m", "to": "now"},
        "timepicker": {},
        "timezone": "",
        "title": "LLM Inference Overview",
        "uid": "llm-inference-overview",
        "version": 1,
    }

    out_dir = os.path.join("grafana", "dashboards")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "llm-overview.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(dash, f, ensure_ascii=False, indent=2)
    print("wrote", out)


if __name__ == "__main__":
    main()

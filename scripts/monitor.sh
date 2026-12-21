#!/bin/bash
# 采样 GPU 与 vLLM 指标，压测时另开终端运行
# 用法: bash monitor.sh [输出文件] [采样间隔秒]
OUT=${1:-gpu_metrics.csv}
INTERVAL=${2:-2}

echo "ts,gpu_util_pct,gpu_mem_used_mb,gpu_mem_total_mb,power_w,sm_clock_mhz,kv_cache_usage_pct" > "$OUT"

while true; do
  ts=$(date +%s)
  gpu=$(nvidia-smi --query-gpu=utilization.gpu,memory.used,memory.total,power.draw,clocks.sm \
        --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d ' ')
  # vLLM 暴露的 Prometheus 指标里尝试取 KV cache 使用率（没有则留空）
  kv=$(curl -s --max-time 1 http://127.0.0.1:8000/metrics 2>/dev/null \
       | grep -E '^vllm:kv_cache_usage_perc' | tail -1 | awk '{print $2}')
  echo "$ts,$gpu,${kv:-}" >> "$OUT"
  sleep "$INTERVAL"
done
